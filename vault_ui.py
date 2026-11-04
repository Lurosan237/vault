"""
vault — Streamlit UI
A web interface for the vault project management + LinkedIn automation tool.

Run with:
    streamlit run vault_ui.py

Or use the desktop launcher:
    Windows: double-click "start.bat"
    Mac:     double-click "start.command"

First launch: you'll be taken through the setup wizard.
Each user gets their own private data folder (users/<name>/).
"""

from __future__ import annotations

import os
import sys
import time
import subprocess
from pathlib import Path

import streamlit as st

# ---- Bootstrap: add src/ to path so we can import vault modules ----
_src = Path(__file__).parent / "src"
if _src.exists():
    sys.path.insert(0, str(_src))

from vault import db as dbmod
from vault import inbox
from vault import models as m
from vault.config import load_config, save_config
from vault.backend_catalog import BACKEND_PROFILES
from vault.llm_backend import BACKENDS
from vault.voice_analyzer import (
    load_profile as _load_voice_profile,
    analyze_posts,
    save_profile as _save_voice_profile,
    load_samples_from_db,
)
from vault.post_generator import generate_draft, save_draft, score_against_profile
from vault.scraper.orchestrator import run_weekly_scrape
from vault.linkedin_poster import check_caps, LinkedInPoster, MockPoster

# ---------------------------------------------------------------------------
# Paths & app-wide constants
# ---------------------------------------------------------------------------

APP_DIR   = Path(__file__).parent.resolve()
USERS_DIR = APP_DIR / "users"
USERS_DIR.mkdir(exist_ok=True)


def user_dir(username: str) -> Path:
    p = USERS_DIR / _slugify(username)
    p.mkdir(parents=True, exist_ok=True)
    return p


def user_db_path(username: str) -> Path:
    return user_dir(username) / "vault.db"


def user_config_path(username: str) -> Path:
    return user_dir(username) / "config.yaml"


def user_voice_profile_path(username: str) -> Path:
    return user_dir(username) / "voice_profile.json"


def _slugify(name: str) -> str:
    """Safe folder name from a display name."""
    import re
    return re.sub(r"[^a-zA-Z0-9_\-]", "_", name.strip())


def list_users() -> list[str]:
    return [d.name for d in USERS_DIR.iterdir() if d.is_dir()]


def _conn_for_user(username: str):
    db_path = user_db_path(username)
    dbmod.init_db(str(db_path))
    return dbmod.connect(str(db_path))


def _cfg_for_user(username: str):
    cfg_path = user_config_path(username)
    return load_config(str(cfg_path))


# ---------------------------------------------------------------------------
# Session state bootstrap
# ---------------------------------------------------------------------------

def _init_state():
    defaults = {
        "username": None,
        "setup_done": False,
        "setup_step": 0,
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


_init_state()


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_STATUS_COLORS = {
    "candidate":  ("🔍", "#6b7280"),
    "backlog":    ("📋", "#6b7280"),
    "active":     ("✅", "#16a34a"),
    "paused":     ("⏸️",  "#ca8a04"),
    "done":       ("🏁", "#2563eb"),
    "archived":   ("📦", "#374151"),
}

_SIZE_LABELS = {
    "weekend":   "🎯 Weekend",
    "month":     "📆 Month",
    "long_haul": "🚀 Long-haul",
}

_SIZE_COLORS = {
    "weekend":   "#16a34a",
    "month":     "#ca8a04",
    "long_haul": "#7c3aed",
}

_DRAFT_EMOJI = {
    "draft":    "📝",
    "approved": "✅",
    "posted":   "🔗",
    "rejected": "❌",
}


def _pbar(pct: int, color: str = "#16a34a") -> str:
    return (
        f"<div style='background:#e5e7eb;border-radius:4px;height:8px;width:100%'>"
        f"<div style='background:{color};border-radius:4px;height:8px;width:{pct}%'></div>"
        f"</div>"
    )


# ---------------------------------------------------------------------------
# PAGE: Login
# ---------------------------------------------------------------------------

def page_login():
    col1, col2, col3 = st.columns([1, 2, 1])
    with col2:
        st.divider()
        st.markdown("## 🗃️ vault")
        st.caption("Project management + LinkedIn automation")
        st.divider()

        users = list_users()
        st.session_state["username"] = None

        if users:
            st.subheader("Who's using vault?")
            for u in sorted(users):
                udir = user_dir(u)
                has_config = (udir / "config.yaml").exists()
                tag = " ✅" if has_config else " ⚙️"
                if st.button(f"👤 {u}{tag}", use_container_width=True, key=f"login_{u}"):
                    st.session_state["username"] = u
                    st.session_state["setup_done"] = has_config
                    st.rerun()
            st.divider()
            st.subheader("New here?")
        else:
            st.subheader("Welcome to vault 👋")
            st.markdown("Create your profile to get started.")

        with st.form("create_user"):
            new_name = st.text_input(
                "Your name",
                placeholder="e.g. Alex",
                help="This creates a private folder for your data. No password needed.",
                key="new_user_name",
            )
            submitted = st.form_submit_button("➕ Create profile", type="primary", use_container_width=True)
            if submitted and new_name.strip():
                name = new_name.strip()
                slug = _slugify(name)
                if slug in list_users():
                    st.error(f"A profile named '{name}' already exists.")
                else:
                    udir = user_dir(name)
                    (udir / "config.yaml").write_text(
                        "database: vault.db\n"
                        "interests:\n  topics: []\n  blocklist: []\n"
                        "scraping:\n  max_candidates_per_week: 10\n  min_interest_match: 1\n"
                        "  sources:\n    github_trending: {enabled: true, languages: [], since: daily}\n"
                        "    hackernews: {enabled: true, min_score: 10, max_items: 30}\n"
                        "    devto: {enabled: true, tags: [], max_items: 20}\n"
                        "linkedin:\n  mode: review_queue\n  llm_backend: gemini\n"
                    )
                    dbmod.init_db(str(udir / "vault.db"))
                    st.session_state["username"] = name
                    st.session_state["setup_done"] = False
                    st.rerun()
            elif submitted:
                st.error("Please enter a name.")


# ---------------------------------------------------------------------------
# PAGE: Setup wizard
# ---------------------------------------------------------------------------

_BACKEND_OPTIONS = [
    {
        "name": b["name"],
        "label": b["label"],
        "desc": b["description"],
        "needs_key": b["needs_key_env"] is not None,
        "no_local": b["no_local_storage"],
    }
    for b in BACKEND_PROFILES
]


def _test_backend(name: str, api_key: str | None, model: str | None) -> tuple[bool, str]:
    """Try to instantiate and health-check a backend. Returns (ok, message)."""
    try:
        bk = BACKENDS[name]
        kwargs = {}
        if api_key:
            kwargs["api_key"] = api_key
        if model:
            kwargs["model"] = model
        inst = bk(**kwargs)
        return inst.health_check()
    except Exception as e:
        return False, str(e)


def page_setup_wizard():
    username = st.session_state.get("username")
    if not username:
        st.error("No user selected.")
        return

    udir = user_dir(username)
    cfg_path = udir / "config.yaml"
    cfg = load_config(str(cfg_path))

    st.markdown("## 🧙‍♂️ Let's get you set up")
    st.caption("Each step is optional — skip what you don't need. You can run this again anytime.")
    st.divider()

    # --- Step 1: Interests ---
    st.subheader("Step 1 — What do you build?")
    st.markdown("Used by the scraper to score project candidates. Be honest.")
    interests_topics = st.text_input(
        "Your interests",
        value=", ".join(cfg.interests.topics) if cfg.interests.topics else "",
        placeholder="llm, rust, python, cli, web, agents, sqlite",
        help="Comma-separated keywords. The scraper filters candidates by these.",
    ).strip()
    interests_blocklist = st.text_input(
        "Blocklist",
        value=", ".join(cfg.interests.blocklist) if cfg.interests.blocklist else "",
        placeholder="crypto, nft, web3, javascript",
        help="Candidates matching these keywords are skipped.",
    ).strip()
    if st.button("💾 Save interests", key="save_interests"):
        cfg.interests.topics = [t.strip().lower() for t in interests_topics.split(",") if t.strip()]
        cfg.interests.blocklist = [t.strip().lower() for t in interests_blocklist.split(",") if t.strip()]
        save_config(cfg, str(cfg_path))
        st.success("Saved!")
    st.divider()

    # --- Step 2: LLM backend ---
    st.subheader("Step 2 — Choose your LLM backend")
    st.caption("This generates your LinkedIn drafts. Gemini is free (1500 requests/day).")

    backend_options = {b["label"]: b["name"] for b in _BACKEND_OPTIONS}
    current_backend = cfg.linkedin.llm_backend
    current_label = next((b["label"] for b in _BACKEND_OPTIONS if b["name"] == current_backend), list(backend_options.keys())[0])

    selected_label = st.selectbox("Backend", list(backend_options.keys()), index=list(backend_options.keys()).index(current_label))
    selected_backend = backend_options[selected_label]
    selected_info = next(b for b in _BACKEND_OPTIONS if b["name"] == selected_backend)
    st.markdown(selected_info["desc"])

    api_key_input = ""
    model_input = ""
    if selected_info["needs_key"]:
        env_key = selected_info.get("name", "").upper() + "_API_KEY"
        api_key_input = st.text_input(
            f"API key ({env_key})",
            type="password",
            placeholder="Paste your key here...",
        )
        st.caption(f"Get a key: https://aistudio.google.com/apikey")

    if selected_backend in ("ollama", "ollama-cloud"):
        model_input = st.text_input("Model", value="qwen2.5:7b")

    test_col, save_col = st.columns(2)
    with test_col:
        test_btn = st.button("🔬 Test connection")
    with save_col:
        save_btn = st.button("💾 Save backend", type="primary")

    if test_btn:
        key = api_key_input.strip() or None
        model = model_input.strip() or None
        ok, msg = _test_backend(selected_backend, key, model)
        if ok:
            st.success(f"✅ {msg}")
        else:
            st.error(f"❌ {msg}")

    if save_btn:
        import os as _os
        cfg.linkedin.llm_backend = selected_backend
        if api_key_input.strip():
            _os.environ[env_key] = api_key_input.strip()
            env_file = udir / ".env"
            lines = []
            if env_file.exists():
                lines = env_file.read_text().splitlines()
            env_vars = {}
            for l in lines:
                if "=" in l:
                    k, v = l.split("=", 1)
                    env_vars[k.strip()] = v.strip()
            env_vars[env_key] = api_key_input.strip()
            env_file.write_text("\n".join(f"{k}={v}" for k, v in env_vars.items()) + "\n")
        if model_input.strip():
            model_key = f"{selected_backend}_model"
            if hasattr(cfg.linkedin, model_key):
                setattr(cfg.linkedin, model_key, model_input.strip())
        save_config(cfg, str(cfg_path))
        st.success("Saved!")

    st.divider()

    # --- Step 3: Voice samples ---
    st.subheader("Step 3 — Your voice")
    st.markdown("Paste 2–3 LinkedIn posts you've written. The system learns your style.")

    conn = _conn_for_user(username)
    existing_samples = m.list_voice_samples(conn)

    st.caption(f"You have {len(existing_samples)} sample(s).")

    sample_text = st.text_area(
        "Add a sample",
        height=150,
        placeholder="Hey guys, it's been a while since I shipped something...",
        key="setup_sample_text",
    )

    sample_source = st.selectbox("Source", ["manual", "approved_draft", "edited_linkedin", "imported"], key="setup_sample_source")

    add_col, analyze_col = st.columns(2)
    with add_col:
        if st.button("➕ Add sample", type="primary", disabled=not sample_text.strip()):
            sid = m.add_voice_sample(conn, sample_text.strip(), source=sample_source)
            st.success(f"Sample #{sid} added")
            st.rerun()
    with analyze_col:
        if st.button("🔄 Re-analyze voice"):
            all_samples = load_samples_from_db(conn)
            if all_samples:
                prof = analyze_posts(all_samples)
                _save_voice_profile(prof, str(user_voice_profile_path(username)))
                st.success(f"Profile updated from {len(all_samples)} samples")
            else:
                st.warning("Add some samples first")

    if existing_samples:
        st.markdown("**Your samples:**")
        for s in existing_samples:
            with st.expander(f"Sample #{s['id']} — {s['source']} — {s['created_at']}", expanded=False):
                st.markdown(s["content"])

    st.divider()

    # --- Step 4: LinkedIn ---
    st.subheader("Step 4 — LinkedIn (optional)")
    st.markdown("If you want to auto-post, import your LinkedIn session cookies.")

    li_mode = st.selectbox("Posting mode", ["review_queue", "auto"], index=0 if cfg.linkedin.mode != "auto" else 1)
    dry_run = st.checkbox("Dry run (don't actually post)", value=cfg.linkedin.post_dry_run)

    if st.button("💾 Save LinkedIn settings"):
        cfg.linkedin.mode = li_mode
        cfg.linkedin.post_dry_run = dry_run
        save_config(cfg, str(cfg_path))
        st.success("Saved!")

    st.markdown("**Import cookies** (optional):")
    cookie_help = (
        "1. Open linkedin.com in Chrome, log in\n"
        "2. Install the 'Cookie Editor' extension\n"
        "3. Click it → Export → Copy as JSON\n"
        "4. Paste below"
    )
    st.caption(cookie_help)
    cookies_json = st.text_area("Cookies JSON", height=100, placeholder='[{"name":"li_at","value":"..."}]', key="li_cookies_input")
    if st.button("🔐 Encrypt & save cookies", disabled=not cookies_json.strip()):
        try:
            import json
            parsed = json.loads(cookies_json)
            cookies_path = udir / "linkedin_cookies.enc"
            try:
                from vault.linkedin_auth import encrypt_cookies, LinkedInCookies
                cookies_obj = LinkedInCookies.from_json_list(parsed)
                encrypt_cookies(cookies_obj, str(cookies_path))
                cfg.linkedin.cookies_path = str(cookies_path.relative_to(udir))
                save_config(cfg, str(cfg_path))
                st.success("Cookies saved and encrypted!")
            except Exception as e:
                st.error(f"Failed: {e}")
        except json.JSONDecodeError:
            st.error("Invalid JSON — paste the raw JSON from Cookie Editor.")

    st.divider()

    # --- Done ---
    st.success("Setup complete! Go to the Dashboard →")

    cfg.interests.topics = [t.strip().lower() for t in interests_topics.split(",") if t.strip()]
    cfg.interests.blocklist = [t.strip().lower() for t in interests_blocklist.split(",") if t.strip()]
    save_config(cfg, str(cfg_path))
    st.session_state["setup_done"] = True

    if st.button("🚀 Go to dashboard", type="primary"):
        st.session_state["page"] = "dashboard"
        st.rerun()


# ---------------------------------------------------------------------------
# PAGE: Dashboard
# ---------------------------------------------------------------------------

def page_dashboard(username: str):
    conn = _conn_for_user(username)

    st.title("📊 Dashboard")

    projects = m.list_projects(conn)
    active = [p for p in projects if p.status == "active"]
    candidates = [p for p in projects if p.status == "candidate"]
    drafts = m.list_drafts(conn)
    pending = [d for d in drafts if d["status"] == "draft"]
    approved = [d for d in drafts if d["status"] == "approved"]

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Total projects", len(projects))
    m2.metric("Active", len(active))
    m3.metric("Candidates", len(candidates))
    m4.metric("Pending drafts", len(pending))

    st.divider()

    col_left, col_right = st.columns([2, 1])

    with col_left:
        st.subheader("Active projects")
        if not active:
            st.info("No active projects yet. Add one or promote a candidate.")
        else:
            for p in sorted(active, key=lambda x: -x.progress):
                size_emoji = {"weekend": "🎯", "month": "📆", "long_haul": "🚀"}.get(p.size or "", "📋")
                tags = ", ".join(p.tags[:4]) if p.tags else "—"
                pct = p.progress or 0
                color = _SIZE_COLORS.get(p.size or "", "#16a34a")
                st.markdown(
                    f"**{size_emoji} {p.title}**  `[{p.size or '?'}]`  `{pct}%`\n"
                    f"{_pbar(pct, color)}\n"
                    f"_{tags}_"
                )
                st.caption(f"Updated {p.updated_at or 'never'}")
                st.divider()

    with col_right:
        st.subheader("Active size mix")
        counts = m.active_size_counts(conn)
        if counts:
            labels = [_SIZE_LABELS.get(k, k) for k in counts]
            vals = list(counts.values())
            st.bar_chart({l: [v] for l, v in zip(labels, vals)}, horizontal=True, height=120)
        else:
            st.info("No active projects yet.")

        st.divider()
        st.subheader("Draft queue")
        c1, c2 = st.columns(2)
        c1.metric("Pending", len(pending))
        c2.metric("Approved", len(approved))
        if approved:
            st.success(f"{len(approved)} ready to post")
        else:
            st.info("No approved drafts")

        st.divider()
        st.subheader("LinkedIn")
        cap = check_caps(conn)
        if cap.can_post:
            st.success(f"Can post — {cap.reason}")
        else:
            st.warning(f"Can't post — {cap.reason}")
        st.caption(f"Today: {cap.posts_today}/{cap.daily_cap} | Week: {cap.posts_this_week}/{cap.weekly_cap}")


# ---------------------------------------------------------------------------
# PAGE: Projects
# ---------------------------------------------------------------------------

def page_projects(username: str):
    st.title("📋 Projects")
    conn = _conn_for_user(username)

    tab_all, tab_add, tab_candidates = st.tabs(["All projects", "➕ Add new", "🔍 Candidates"])

    with tab_all:
        projects = m.list_projects(conn)
        if not projects:
            st.info("No projects yet. Add one or run a scrape.")
        else:
            c1, c2, c3 = st.columns([2, 1, 1])
            search = c1.text_input("Search", placeholder="Filter by title...")
            s_filter = c2.selectbox("Status", ["all"] + m.ALL_STATUSES)
            sz_filter = c3.selectbox("Size", ["all"] + m.ALL_SIZES)

            filtered = projects
            if search:
                filtered = [p for p in filtered if search.lower() in p.title.lower()]
            if s_filter != "all":
                filtered = [p for p in filtered if p.status == s_filter]
            if sz_filter != "all":
                filtered = [p for p in filtered if p.size == sz_filter]

            st.caption(f"{len(filtered)} of {len(projects)}")
            for p in filtered:
                emoji, _ = _STATUS_COLORS.get(p.status, ("", "#6b7280"))
                size_emoji = {"weekend": "🎯", "month": "📆", "long_haul": "🚀"}.get(p.size or "", "📋")
                tags_str = ", ".join(p.tags) if p.tags else ""
                with st.expander(f"{emoji} **{p.title}** `[{p.status}]` {size_emoji} {p.size or ''} {p.progress or 0}%", expanded=False):
                    c_l, c_r = st.columns([3, 1])
                    with c_l:
                        if p.description:
                            st.markdown(p.description)
                        if tags_str:
                            st.markdown(f"**Tags:** {tags_str}")
                        if p.source_url:
                            st.markdown(f"**Source:** [{p.source_url}]({p.source_url})")
                        st.caption(f"Created: {p.created_at} | Updated: {p.updated_at}")
                        a1, a2, a3, a4 = st.columns(4)
                        ns = None
                        if p.status != "active" and a1.button("▶️ Activate", key=f"act_{p.id}"):
                            ns = m.STATUS_ACTIVE
                        if p.status == "active" and a1.button("⏸️ Pause", key=f"pause_{p.id}"):
                            ns = m.STATUS_PAUSED
                        if p.status in ("active", "paused") and a2.button("🏁 Done", key=f"done_{p.id}"):
                            ns = m.STATUS_DONE
                        if p.status not in ("archived",) and a3.button("📦 Archive", key=f"arch_{p.id}"):
                            ns = m.STATUS_ARCHIVED
                        if p.status == "candidate" and a4.button("🗑️ Delete", key=f"del_{p.id}"):
                            conn.execute("DELETE FROM projects WHERE id = ?", (p.id,))
                            conn.commit()
                            st.rerun()
                        if ns:
                            extra = {"touch_promoted": True} if ns == m.STATUS_ACTIVE else {}
                            m.update_status(conn, p.id, ns, **extra)
                            st.rerun()
                    with c_r:
                        prog = st.slider("Progress", 0, 100, p.progress or 0, key=f"prog_{p.id}")
                        if st.button("💾 Save", key=f"sp_{p.id}"):
                            m.update_progress(conn, p.id, prog)
                            st.rerun()

    with tab_add:
        with st.form("add_proj", clear_on_submit=True):
            title = st.text_input("Title *", placeholder="Build a CLI tool in Rust")
            description = st.text_area("Description")
            size = st.selectbox("Size", [""] + list(m.ALL_SIZES),
                                format_func=lambda s: _SIZE_LABELS.get(s, s) if s else "—")
            tags = st.text_input("Tags (comma-separated)", placeholder="rust, cli, sqlite")
            interest = st.slider("Interest level", 0, 10, 5)
            source = st.selectbox("Source", ["manual", "github_trending", "hackernews", "devto", "telegram"])
            submitted = st.form_submit_button("Add project", type="primary")
            if submitted and title:
                proj = m.Project(
                    id=None, title=title, description=description, source=source,
                    source_url=None, status=m.STATUS_BACKLOG, size=size or None,
                    tags=[t.strip() for t in tags.split(",") if t.strip()],
                    interest=interest, progress=0, notes="",
                    created_at=None, updated_at=None, promoted_at=None, completed_at=None,
                )
                pid = m.insert_project(conn, proj)
                st.success(f"Added (id={pid})")
            elif submitted:
                st.error("Title is required")

    with tab_candidates:
        candidates = m.list_projects(conn, status=m.STATUS_CANDIDATE)
        if not candidates:
            st.info("No candidates. Run a scrape to find project ideas.")
        else:
            st.markdown(f"**{len(candidates)} candidate(s)**")
            for p in candidates:
                cols = st.columns([4, 1, 1])
                cols[0].markdown(f"**{p.title}**  `[{p.source}]`  interest={p.interest}/10")
                if p.description:
                    cols[0].caption(p.description[:150])
                if cols[1].button("✅ Promote", key=f"cpromo_{p.id}"):
                    m.update_status(conn, p.id, m.STATUS_ACTIVE, touch_promoted=True)
                    st.rerun()
                if cols[2].button("❌ Dismiss", key=f"cdismiss_{p.id}"):
                    conn.execute("DELETE FROM projects WHERE id = ?", (p.id,))
                    conn.commit()
                    st.rerun()


# ---------------------------------------------------------------------------
# PAGE: Scrape
# ---------------------------------------------------------------------------

def page_scrape(username: str):
    st.title("🔍 Discover projects")
    conn = _conn_for_user(username)
    cfg = _cfg_for_user(username)

    st.markdown(
        "Runs the scraper across **GitHub Trending**, **Hacker News**, and **Dev.to**. "
        "New finds land in the inbox, where the review step analyses them for you."
    )

    col_int, col_src = st.columns([1, 2])
    with col_int:
        st.subheader("Your interests")
        for t in (cfg.interests.topics or []):
            st.markdown(f"- `{t}`")
        if not cfg.interests.topics:
            st.caption("Set interests in Setup → Step 1")
        st.caption("Set in config → `interests.topics`")
    with col_src:
        st.subheader("Sources")
        for name, src in (cfg.scraping.sources or {}).items():
            icon = "🟢" if src.get("enabled", True) else "🔴"
            st.markdown(f"- **{name}**: {icon} {'enabled' if src.get('enabled', True) else 'disabled'}")

    st.divider()

    if st.button("🚀 Run scrape now", type="primary"):
        with st.spinner("Scraping (30–60s)..."):
            try:
                summary = run_weekly_scrape(conn, cfg)
                st.success(f"Done! {summary.candidates_found} found, {summary.new_inserted} new in the inbox.")
                st.json({
                    "candidates_found": summary.candidates_found,
                    "new_inserted": summary.new_inserted,
                    "duplicates_skipped": summary.duplicates_skipped,
                    "blocked_by_blocklist": summary.blocked,
                    "by_source": summary.by_source,
                })
            except Exception as e:
                st.error(f"Failed: {e}")

    st.divider()
    c = inbox.counts(conn)
    st.subheader(f"Inbox — {c['new']} new · {c['analyzed']} analyzed · {c['decided']} decided")
    items = [i for i in inbox.list_items(conn, limit=60) if i.status != inbox.STATUS_DECIDED]
    if not items:
        st.info("Inbox is empty. Run a scrape, or send finds from n8n / Telegram.")
    for it in items[:30]:
        a = it.analysis
        head = f"**{it.title}**  `[{it.source}]`"
        if a:
            head = f"**{a['relevance']}/10** · " + head
        st.markdown(head + f"  \n[{it.url}]({it.url})")
        if a:
            st.caption(a["summary"])
            if a["why_it_matters"]:
                st.caption("Why you: " + a["why_it_matters"])
        else:
            st.caption("Waiting for review.")
        cols = st.columns([1, 1, 1, 3])
        if cols[0].button("↻ Recreate", key=f"rec_{it.id}"):
            inbox.decide(conn, it.id, inbox.DECISION_RECREATE)
            st.rerun()
        if cols[1].button("✦ Build new", key=f"new_{it.id}"):
            inbox.decide(conn, it.id, inbox.DECISION_BUILD_NEW)
            st.rerun()
        if cols[2].button("Skip", key=f"skip_{it.id}"):
            inbox.decide(conn, it.id, inbox.DECISION_SKIP)
            st.rerun()


# ---------------------------------------------------------------------------
# PAGE: Drafts
# ---------------------------------------------------------------------------

def page_drafts(username: str):
    st.title("✍️ Drafts")
    conn = _conn_for_user(username)
    cfg = _cfg_for_user(username)
    vpath = user_voice_profile_path(username)
    profile = _load_voice_profile(str(vpath)) if vpath.exists() else None

    pending   = m.list_drafts(conn, "draft")
    approved  = m.list_drafts(conn, "approved")
    posted    = m.list_drafts(conn, "posted")
    rejected  = m.list_drafts(conn, "rejected")

    tabs = st.tabs([
        f"📝 Pending ({len(pending)})",
        f"✅ Approved ({len(approved)})",
        f"🔗 Posted ({len(posted)})",
        f"❌ Rejected ({len(rejected)})",
        "✨ Generate",
    ])

    def _render(d: dict, actions=True):
        emoji = _DRAFT_EMOJI.get(d["status"], "📝")
        proj_title = d["project_title"] or f"project #{d['project_id']}"
        st.markdown(f"### {emoji} Draft #{d['id']} — {proj_title}")
        st.caption(
            f"Backend: {d.get('backend', '?')} | "
            f"Voice score: {d.get('voice_score', '?') or '?'} | "
            f"Created: {d.get('created_at', '?')}"
        )
        st.markdown(d["content"])
        if d.get("notes"):
            st.caption(f"Notes: {d['notes']}")

        if not actions:
            return

        c1, c2, c3 = st.columns(3)
        if d["status"] == "draft":
            if c1.button("✅ Approve", key=f"app_{d['id']}"):
                m.update_draft_status(conn, d["id"], "approved")
                st.rerun()
            with c2:
                reason = st.text_input("Reason", key=f"rj_{d['id']}", placeholder="too corporate...")
                if st.button("❌ Reject", key=f"rej_{d['id']}"):
                    m.update_draft_status(conn, d["id"], "rejected")
                    conn.execute(
                        "INSERT OR IGNORE INTO voice_rejections(reason, draft_content, project_id) VALUES (?, ?, ?)",
                        (reason or "no reason given", d["content"][:1000], d["project_id"]),
                    )
                    conn.commit()
                    st.rerun()
        if d["status"] == "approved":
            if c1.button("🔗 Post to LinkedIn", key=f"post_{d['id']}"):
                with st.spinner("Posting..."):
                    poster = MockPoster()  # swap for LinkedInPoster for real
                    result = poster.post(d["content"], draft_id=d["id"])
                    if result.success:
                        m.update_draft_status(conn, d["id"], "posted")
                        st.success("Posted!")
                    else:
                        st.error(f"Failed: {result.message}")
                    st.rerun()

    with tabs[0]:
        if not pending:
            st.info("No pending drafts. Generate one from the 'Generate' tab.")
        else:
            for d in pending:
                _render(d); st.divider()

    with tabs[1]:
        if not approved:
            st.info("No approved drafts.")
        else:
            for d in approved:
                _render(d); st.divider()

    with tabs[2]:
        if not posted:
            st.info("Nothing posted yet.")
        else:
            for d in posted:
                _render(d, actions=False); st.divider()

    with tabs[3]:
        if not rejected:
            st.info("No rejections.")
        else:
            for d in rejected:
                _render(d, actions=False); st.divider()

    with tabs[4]:
        st.markdown("Generate a LinkedIn draft for an active project.")
        projects = m.list_projects(conn, status=m.STATUS_ACTIVE)
        if not projects:
            st.warning("No active projects. Add or promote one in the Projects tab first.")
        else:
            opts = {f"#{p.id} — {p.title}": p for p in projects}
            sel = st.selectbox("Project", list(opts.keys()))
            project = opts[sel]

            c1, c2 = st.columns(2)
            post_type = c1.selectbox("Post type", [
                "project_milestone", "quick_win", "anti_linkedin_rant", "learning_moment",
            ])
            backend = c2.selectbox("Backend", [
                cfg.linkedin.llm_backend or "gemini", "ollama", "template",
            ])
            do_save = st.checkbox("Save to review queue", value=True)

            if st.button("✨ Generate", type="primary"):
                with st.spinner("Generating (10–30s)..."):
                    try:
                        gen = generate_draft(
                            conn, project, profile,
                            post_type=post_type, backend_name=backend,
                        )
                        vs = score_against_profile(gen.text, profile) if profile else None
                        st.markdown("### Generated")
                        st.info(
                            f"Backend: {gen.backend} | "
                            f"Confidence: {gen.confidence:.0%} | "
                            f"Voice score: {f'{vs:.2f}' if vs else '?'}"
                        )
                        st.markdown(gen.text)
                        if do_save:
                            did = save_draft(conn, project, gen)
                            st.success(f"Saved as draft #{did}")
                    except Exception as e:
                        st.error(f"Generation failed: {e}")


# ---------------------------------------------------------------------------
# PAGE: Voice
# ---------------------------------------------------------------------------

def page_voice(username: str):
    st.title("🎙️ Voice profile")
    conn = _conn_for_user(username)
    vpath = user_voice_profile_path(username)
    profile = _load_voice_profile(str(vpath)) if vpath.exists() else None

    tabs = st.tabs(["Profile", "Samples", "➕ Add sample"])

    with tabs[0]:
        if not profile:
            st.info("No voice profile yet. Add samples to build it.")
        else:
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Samples", profile.sample_count)
            c1.metric("Total chars", profile.total_chars)
            c2.metric("Avg post length", f"{profile.avg_post_length:.0f}")
            c2.metric("Avg sentence length", f"{profile.avg_sentence_length:.0f}")
            c3.metric("Em dashes", profile.em_dash_count)
            c3.metric("Ellipses", profile.ellipsis_count)
            c4.metric("Lowercase 'i'", f"{profile.lowercase_i_ratio:.0%}")

            st.divider()
            traits = []
            if profile.uses_hey_guys:           traits.append("🎯 Uses 'hey guys' opener")
            if profile.uses_here_i_am_again:    traits.append("📍 Uses 'here I am again'")
            if profile.uses_see_you_next_time:   traits.append("👋 Uses 'see you next time' sign-off")
            if profile.uses_still_hate:          traits.append("😤 Uses 'still hate' pattern")
            if profile.self_deprecation_count > 0: traits.append(f"😅 Self-deprecation: {profile.self_deprecation_count}")
            if profile.subversion_count > 0:      traits.append(f"🎭 Subversion moves: {profile.subversion_count}")
            if traits:
                st.markdown("**Detected style traits:**")
                for t in traits:
                    st.markdown(f"- {t}")
            if profile.common_openers:
                st.markdown(f"**Top opener:** `\"{profile.common_openers[0]}\"`")
            if profile.common_signoffs:
                st.markdown(f"**Top sign-off:** `\"{profile.common_signoffs[0]}\"`")

            st.divider()
            st.json(profile.to_dict())

    with tabs[1]:
        samples = m.list_voice_samples(conn)
        st.caption(f"{len(samples)} sample(s)")
        if not samples:
            st.info("No samples yet. Add one below.")
        else:
            for s in samples:
                with st.expander(f"Sample #{s['id']} — {s['source']} — {s['created_at']}", expanded=False):
                    st.markdown(s["content"])
                    if st.button("🗑️ Remove", key=f"vs_{s['id']}"):
                        conn.execute("DELETE FROM voice_samples WHERE id = ?", (s["id"],))
                        conn.commit()
                        st.rerun()

    with tabs[2]:
        st.markdown("Add a post you've written to teach the system your voice.")
        sample_text = st.text_area("Paste your post", height=200, placeholder="Hey guys, it's been a while since I shipped something...")
        source = st.selectbox("Source", ["manual", "approved_draft", "edited_linkedin", "imported"])
        add_it = st.button("➕ Add sample", type="primary", disabled=not sample_text.strip())

        if add_it and sample_text.strip():
            sid = m.add_voice_sample(conn, sample_text.strip(), source=source)
            st.success(f"Added sample #{sid}")

            all_s = load_samples_from_db(conn)
            if all_s:
                new_prof = analyze_posts(all_s)
                _save_voice_profile(new_prof, str(vpath))
                st.success("Profile updated!")
            st.rerun()


# ---------------------------------------------------------------------------
# PAGE: LinkedIn
# ---------------------------------------------------------------------------

def page_linkedin(username: str):
    st.title("🔗 LinkedIn")
    conn = _conn_for_user(username)
    cfg = _cfg_for_user(username)

    cap = check_caps(conn)
    c1, c2, c3 = st.columns(3)
    c1.metric("Today", f"{cap.posts_today}/{cap.daily_cap}")
    c2.metric("This week", f"{cap.posts_this_week}/{cap.weekly_cap}")
    c3.metric("Can post?", "✅ Yes" if cap.can_post else "⛔ No")

    st.markdown(cap.reason)

    st.divider()
    t_queue, t_history = st.tabs(["Post queue", "Post history"])

    with t_queue:
        approved = m.list_drafts(conn, "approved")
        if not approved:
            st.info("No approved drafts. Approve one in the Drafts tab first.")
        else:
            st.markdown(f"**{len(approved)} ready to post**")
            for d in approved:
                cols = st.columns([4, 1])
                cols[0].markdown(f"**#{d['id']}** — {d['project_title']}")
                cols[0].markdown(d["content"][:300] + ("..." if len(d["content"]) > 300 else ""))
                cols[0].caption(d.get("created_at", "?"))
                if cols[1].button("🔗 Post", key=f"li_{d['id']}"):
                    with st.spinner("Posting..."):
                        poster = MockPoster()  # swap for real poster
                        result = poster.post(d["content"], draft_id=d["id"])
                        if result.success:
                            m.update_draft_status(conn, d["id"], "posted")
                            st.success("Posted!")
                        else:
                            st.error(f"Failed: {result.message}")
                        st.rerun()

    with t_history:
        posted = m.list_drafts(conn, "posted")
        if not posted:
            st.info("No posts yet.")
        else:
            for d in posted:
                st.markdown(f"**#{d['id']}** — {d['project_title']} — {d.get('posted_at', '?')}")
                st.markdown(d["content"][:400] + ("..." if len(d["content"]) > 400 else ""))
                st.divider()


# ---------------------------------------------------------------------------
# PAGE: Settings
# ---------------------------------------------------------------------------

def page_settings(username: str):
    st.title("⚙️ Settings")

    udir = user_dir(username)
    cfg_path = udir / "config.yaml"
    cfg = _cfg_for_user(username)

    tab_profile, tab_setup = st.tabs(["Profile", "Re-run setup wizard"])

    with tab_profile:
        st.subheader(f"Logged in as: 👤 {username}")
        st.caption(f"Data folder: `users/{_slugify(username)}/`")
        st.divider()
        st.warning("⚠️ Logging out will not delete your data. You can log back in anytime.")
        if st.button("🚪 Log out", type="secondary"):
            st.session_state["username"] = None
            st.session_state["setup_done"] = False
            st.rerun()

    with tab_setup:
        st.markdown("Re-run the setup wizard to change your backend, API key, voice samples, or interests.")
        if st.button("🔄 Open setup wizard"):
            st.session_state["setup_done"] = False
            st.session_state["page"] = "setup"
            st.rerun()


# ---------------------------------------------------------------------------
# Main router
# ---------------------------------------------------------------------------

def main():
    st.set_page_config(page_title="vault", page_icon="🗃️", layout="wide")
    username = st.session_state.get("username")

    # No user → login page
    if not username:
        page_login()
        return

    # User exists but no config → run setup wizard first
    udir = user_dir(username)
    has_config = (udir / "config.yaml").exists()

    if not has_config or not st.session_state.get("setup_done", False):
        page_setup_wizard()
        return

    # ---- Sidebar navigation ----
    st.sidebar.title(f"🗃️ vault")
    st.sidebar.caption(f"👤 {username}")

    pages = {
        "📊 Dashboard":  "dashboard",
        "📋 Projects":   "projects",
        "🔍 Scrape":     "scrape",
        "✍️ Drafts":     "drafts",
        "🎙️ Voice":      "voice",
        "🔗 LinkedIn":    "linkedin",
        "⚙️ Settings":    "settings",
    }

    selection = st.sidebar.radio("Navigate", list(pages.keys()))

    st.sidebar.divider()
    st.sidebar.caption(f"DB: `users/{_slugify(username)}/vault.db`")
    if st.sidebar.button("🚪 Log out"):
        st.session_state["username"] = None
        st.session_state["setup_done"] = False
        st.rerun()

    # ---- Run selected page ----
    page = pages[selection]
    {
        "dashboard":  page_dashboard,
        "projects":   page_projects,
        "scrape":     page_scrape,
        "drafts":     page_drafts,
        "voice":      page_voice,
        "linkedin":   page_linkedin,
        "settings":   page_settings,
    }[page](username)


if __name__ == "__main__":
    main()
