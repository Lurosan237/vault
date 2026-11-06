"""Config loader. Reads config.yaml from repo root (or wherever --config says)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# Load .env file so API keys (GEMINI_API_KEY, etc.) are available to backends
# even when the user sets them via the wizard (which writes to .env).
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # python-dotenv not installed — keys must be set via real env vars

from typing import Any

try:
    import yaml
    _HAS_YAML = True
except ImportError:
    yaml = None  # type: ignore[assignment]
    _HAS_YAML = False

DEFAULT_CONFIG_PATH = Path("config.yaml")
# The repo root (src/vault/config.py -> ../../), home of vault's own config.yaml.
INSTALL_ROOT = Path(__file__).resolve().parents[2]


def default_config_path() -> Path:
    """Where to read config from when --config isn't given: $VAULT_CONFIG, then
    ./config.yaml, then vault's own config.yaml. The last one is what lets
    `vault progress 3 40` work from inside a project's folder."""
    import os

    env = os.environ.get("VAULT_CONFIG")
    if env:
        return Path(env)
    if DEFAULT_CONFIG_PATH.exists():
        return DEFAULT_CONFIG_PATH
    return INSTALL_ROOT / "config.yaml"


@dataclass
class Interests:
    topics: list[str] = field(default_factory=list)
    blocklist: list[str] = field(default_factory=list)


@dataclass
class LinkedInConfig:
    mode: str = "review_queue"  # review_queue | auto
    posts_per_week: int = 2
    preferred_days: list[str] = field(default_factory=lambda: ["tuesday", "thursday"])
    preferred_times: list[str] = field(default_factory=lambda: ["09:00", "17:00"])
    voice_model: str = "default"

    # LLM backend. Any of: ollama, ollama-cloud, gemini, groq, openrouter,
    # together, mistral, anthropic, openai, template, mock
    llm_backend: str = "gemini"  # best free tier for new users
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"
    ollama_cloud_url: str = "https://ollama.com"
    ollama_cloud_model: str = "qwen2.5:7b"
    gemini_model: str = "gemini-2.5-flash"
    groq_model: str = "llama-3.1-8b-instant"
    openrouter_model: str = "meta-llama/llama-3.1-8b-instruct:free"
    together_model: str = "meta-llama/Llama-3.1-8B-Instruct-Turbo"
    mistral_model: str = "mistral-small-latest"
    anthropic_model: str = "claude-sonnet-5-5"
    openai_model: str = "gpt-4o-mini"

    # Active learning — approved drafts become new voice samples
    learn_from_approvals: bool = True
    min_voice_score_to_learn: float = 0.0  # 0 = learn everything approved

    # Posting caps
    daily_cap: int = 2
    weekly_cap: int = 5
    cooldown_hours: int = 4
    active_hours_start: str = "09:00"
    active_hours_end: str = "21:00"

    # LinkedIn cookies (encrypted at rest by linkedin_auth.py)
    cookies_path: str = "data/linkedin_cookies.enc"

    # Posting behavior
    post_dry_run: bool = False  # if true, log but don't actually post
    headless_browser: bool = True


@dataclass
class TelegramConfig:
    enabled: bool = False
    token_env: str = "TELEGRAM_BOT_TOKEN"
    allowed_chat_ids: list[int] = field(default_factory=list)


@dataclass
class ScrapingConfig:
    # New inbox items per scrape run. The keyword match is only a pre-sort now;
    # the review step does the real judging, so the threshold defaults to 0.
    max_candidates_per_week: int = 40
    min_interest_match: int = 0
    sources: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class InboxConfig:
    """Housekeeping so undecided finds don't pile up. Expiry isn't a decision."""
    low_relevance: int = 3
    expire_low_after_days: int = 3
    expire_after_days: int = 21
    attention_min_relevance: int = 4


@dataclass
class ProjectsConfig:
    """Where Start puts a project's folder, and whether it opens Claude there."""
    workspace_root: str = str(INSTALL_ROOT.parent / "vault-projects")
    kickoff_on_start: bool = True


DEFAULT_EXPLORE_SUBJECTS = ['space', 'robotics', 'electronics', 'climate tech', 'biotech', 'cybersecurity', 'hardware', 'game development', 'startups', 'science']


@dataclass
class ExploreConfig:
    """Subjects outside your interests, shown on the Explore page."""
    subjects: list[str] = field(default_factory=lambda: list(DEFAULT_EXPLORE_SUBJECTS))
    per_subject: int = 4
    cache_minutes: int = 30


@dataclass
class AppConfig:
    """What the desktop app does when it opens."""
    start_n8n: bool = True                  # start local n8n if it isn't running
    stop_n8n_on_quit: bool = True           # ...and stop it again if the app started it
    catchup_scrape_after_hours: int = 12    # scrape on open if the last scrape is older (0 = off)


@dataclass
class ApiConfig:
    """Local HTTP API (`vault serve`) that n8n and the desktop app talk to."""
    host: str = "127.0.0.1"
    port: int = 8765
    token_env: str = "VAULT_API_TOKEN"  # if that env var is set, require X-Vault-Token
    n8n_url: str = "http://127.0.0.1:5678"  # for the app's status check


@dataclass
class Config:
    database: str = "data/vault.db"
    interests: Interests = field(default_factory=Interests)
    scraping: ScrapingConfig = field(default_factory=ScrapingConfig)
    linkedin: LinkedInConfig = field(default_factory=LinkedInConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    api: ApiConfig = field(default_factory=ApiConfig)
    inbox: InboxConfig = field(default_factory=InboxConfig)
    projects: ProjectsConfig = field(default_factory=ProjectsConfig)
    app: AppConfig = field(default_factory=AppConfig)
    explore: ExploreConfig = field(default_factory=ExploreConfig)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Config":
        interests_data = data.get("interests", {})
        scraping_data = data.get("scraping", {})
        linkedin_data = data.get("linkedin", {})
        telegram_data = data.get("telegram", {})
        api_data = data.get("api", {})
        inbox_data = data.get("inbox", {})
        projects_data = data.get("projects", {})
        app_data = data.get("app", {})
        explore_data = data.get("explore", {})

        return cls(
            database=data.get("database", "data/vault.db"),
            interests=Interests(
                topics=[t.lower() for t in interests_data.get("topics", [])],
                blocklist=[t.lower() for t in interests_data.get("blocklist", [])],
            ),
            scraping=ScrapingConfig(
                max_candidates_per_week=scraping_data.get("max_candidates_per_week", 40),
                min_interest_match=scraping_data.get("min_interest_match", 0),
                sources=scraping_data.get("sources", {}),
            ),
            linkedin=LinkedInConfig(
                mode=linkedin_data.get("mode", "review_queue"),
                posts_per_week=linkedin_data.get("posts_per_week", 2),
                preferred_days=linkedin_data.get("preferred_days", ["tuesday", "thursday"]),
                preferred_times=linkedin_data.get("preferred_times", ["09:00", "17:00"]),
                voice_model=linkedin_data.get("voice_model", "default"),
                llm_backend=linkedin_data.get("llm_backend", "gemini"),
                ollama_url=linkedin_data.get("ollama_url", "http://localhost:11434"),
                ollama_model=linkedin_data.get("ollama_model", "qwen2.5:7b"),
                ollama_cloud_url=linkedin_data.get("ollama_cloud_url", "https://ollama.com"),
                ollama_cloud_model=linkedin_data.get("ollama_cloud_model", "qwen2.5:7b"),
                gemini_model=linkedin_data.get("gemini_model", "gemini-2.5-flash"),
                groq_model=linkedin_data.get("groq_model", "llama-3.1-8b-instant"),
                openrouter_model=linkedin_data.get(
                    "openrouter_model", "meta-llama/llama-3.1-8b-instruct:free"
                ),
                together_model=linkedin_data.get(
                    "together_model", "meta-llama/Llama-3.1-8B-Instruct-Turbo"
                ),
                mistral_model=linkedin_data.get("mistral_model", "mistral-small-latest"),
                anthropic_model=linkedin_data.get("anthropic_model", "claude-sonnet-5-5"),
                openai_model=linkedin_data.get("openai_model", "gpt-4o-mini"),
                learn_from_approvals=linkedin_data.get("learn_from_approvals", True),
                min_voice_score_to_learn=linkedin_data.get("min_voice_score_to_learn", 0.0),
                daily_cap=linkedin_data.get("daily_cap", 2),
                weekly_cap=linkedin_data.get("weekly_cap", 5),
                cooldown_hours=linkedin_data.get("cooldown_hours", 4),
                active_hours_start=linkedin_data.get("active_hours_start", "09:00"),
                active_hours_end=linkedin_data.get("active_hours_end", "21:00"),
                cookies_path=linkedin_data.get("cookies_path", "data/linkedin_cookies.enc"),
                post_dry_run=linkedin_data.get("post_dry_run", False),
                headless_browser=linkedin_data.get("headless_browser", True),
            ),
            telegram=TelegramConfig(
                enabled=telegram_data.get("enabled", False),
                token_env=telegram_data.get("token_env", "TELEGRAM_BOT_TOKEN"),
                allowed_chat_ids=telegram_data.get("allowed_chat_ids", []),
            ),
            api=ApiConfig(
                host=api_data.get("host", "127.0.0.1"),
                port=int(api_data.get("port", 8765)),
                token_env=api_data.get("token_env", "VAULT_API_TOKEN"),
                n8n_url=api_data.get("n8n_url", "http://127.0.0.1:5678"),
            ),
            inbox=InboxConfig(
                low_relevance=int(inbox_data.get("low_relevance", 3)),
                expire_low_after_days=int(inbox_data.get("expire_low_after_days", 3)),
                expire_after_days=int(inbox_data.get("expire_after_days", 21)),
                attention_min_relevance=int(inbox_data.get("attention_min_relevance", 4)),
            ),
            projects=ProjectsConfig(
                workspace_root=projects_data.get("workspace_root", ProjectsConfig.workspace_root),
                kickoff_on_start=bool(projects_data.get("kickoff_on_start", True)),
            ),
            app=AppConfig(
                start_n8n=bool(app_data.get("start_n8n", True)),
                stop_n8n_on_quit=bool(app_data.get("stop_n8n_on_quit", True)),
                catchup_scrape_after_hours=int(app_data.get("catchup_scrape_after_hours", 12)),
            ),
            explore=ExploreConfig(
                subjects=[str(x).lower() for x in explore_data.get("subjects", DEFAULT_EXPLORE_SUBJECTS)],
                per_subject=int(explore_data.get("per_subject", 4)),
                cache_minutes=int(explore_data.get("cache_minutes", 30)),
            ),
        )


def load_config(path: str | Path = DEFAULT_CONFIG_PATH) -> Config:
    p = Path(path)
    if not p.exists() or not _HAS_YAML:
        # Missing config or no yaml lib — return a default.
        return Config()
    with p.open() as f:
        try:
            data = yaml.safe_load(f) or {}
        except Exception:  # noqa: BLE001
            return Config()
    cfg = Config.from_dict(data)
    # A relative database path is relative to the config file, not to
    # wherever the command happens to run.
    db = Path(cfg.database)
    if not db.is_absolute():
        cfg.database = str(p.resolve().parent / db)
    return cfg


def save_config(cfg: Config, path: str | Path = DEFAULT_CONFIG_PATH) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    database = Path(cfg.database)
    try:  # keep it relative to the config file when it lives beside it
        database = database.resolve().relative_to(p.resolve().parent)
    except ValueError:
        pass
    out = {
        "database": database.as_posix(),
        "interests": {
            "topics": cfg.interests.topics,
            "blocklist": cfg.interests.blocklist,
        },
        "scraping": {
            "max_candidates_per_week": cfg.scraping.max_candidates_per_week,
            "min_interest_match": cfg.scraping.min_interest_match,
            "sources": cfg.scraping.sources,
        },
        "linkedin": {
            "mode": cfg.linkedin.mode,
            "posts_per_week": cfg.linkedin.posts_per_week,
            "preferred_days": cfg.linkedin.preferred_days,
            "preferred_times": cfg.linkedin.preferred_times,
            "voice_model": cfg.linkedin.voice_model,
            "llm_backend": cfg.linkedin.llm_backend,
            "ollama_url": cfg.linkedin.ollama_url,
            "ollama_model": cfg.linkedin.ollama_model,
            "ollama_cloud_url": cfg.linkedin.ollama_cloud_url,
            "ollama_cloud_model": cfg.linkedin.ollama_cloud_model,
            "gemini_model": cfg.linkedin.gemini_model,
            "groq_model": cfg.linkedin.groq_model,
            "openrouter_model": cfg.linkedin.openrouter_model,
            "together_model": cfg.linkedin.together_model,
            "mistral_model": cfg.linkedin.mistral_model,
            "anthropic_model": cfg.linkedin.anthropic_model,
            "openai_model": cfg.linkedin.openai_model,
            "learn_from_approvals": cfg.linkedin.learn_from_approvals,
            "daily_cap": cfg.linkedin.daily_cap,
            "weekly_cap": cfg.linkedin.weekly_cap,
            "cooldown_hours": cfg.linkedin.cooldown_hours,
            "active_hours_start": cfg.linkedin.active_hours_start,
            "active_hours_end": cfg.linkedin.active_hours_end,
            "post_dry_run": cfg.linkedin.post_dry_run,
        },
        "telegram": {
            "enabled": cfg.telegram.enabled,
            "token_env": cfg.telegram.token_env,
            "allowed_chat_ids": cfg.telegram.allowed_chat_ids,
        },
        "api": {
            "host": cfg.api.host,
            "port": cfg.api.port,
            "token_env": cfg.api.token_env,
            "n8n_url": cfg.api.n8n_url,
        },
        "inbox": {
            "low_relevance": cfg.inbox.low_relevance,
            "expire_low_after_days": cfg.inbox.expire_low_after_days,
            "expire_after_days": cfg.inbox.expire_after_days,
            "attention_min_relevance": cfg.inbox.attention_min_relevance,
        },
        "projects": {
            "workspace_root": cfg.projects.workspace_root,
            "kickoff_on_start": cfg.projects.kickoff_on_start,
        },
        "app": {
            "start_n8n": cfg.app.start_n8n,
            "stop_n8n_on_quit": cfg.app.stop_n8n_on_quit,
            "catchup_scrape_after_hours": cfg.app.catchup_scrape_after_hours,
        },
        "explore": {
            "subjects": cfg.explore.subjects,
            "per_subject": cfg.explore.per_subject,
            "cache_minutes": cfg.explore.cache_minutes,
        },
    }
    with p.open("w") as f:
        yaml.safe_dump(out, f, sort_keys=False, default_flow_style=False)
