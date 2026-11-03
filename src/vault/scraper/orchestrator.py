"""Scraper orchestrator — runs enabled sources, filters, dedupes, inserts.

Returns a summary dict so the CLI can show what happened.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from vault import models
from vault.config import Config
from vault.scraper.base import Candidate, Source, interest_score
from vault.scraper.sources.devto import DevTo
from vault.scraper.sources.github_trending import GitHubTrending
from vault.scraper.sources.hackernews import HackerNews

SOURCE_REGISTRY: dict[str, type[Source]] = {
    "github_trending": GitHubTrending,
    "hackernews": HackerNews,
    "devto": DevTo,
}


@dataclass
class RunSummary:
    candidates_found: int = 0
    new_inserted: int = 0
    duplicates_skipped: int = 0
    blocked: int = 0
    by_source: dict[str, int] = None  # type: ignore[assignment]

    def __post_init__(self):
        if self.by_source is None:
            self.by_source = {}


def run_weekly_scrape(conn: sqlite3.Connection, cfg: Config) -> RunSummary:
    """Run all enabled sources, filter, dedupe, insert. Returns summary."""
    summary = RunSummary()
    max_total = cfg.scraping.max_candidates_per_week
    min_match = cfg.scraping.min_interest_match

    interests = cfg.interests.topics
    blocklist = cfg.interests.blocklist

    enabled = cfg.scraping.sources
    all_candidates: list[Candidate] = []

    for source_name, source_cfg in enabled.items():
        if not source_cfg.get("enabled", False):
            continue
        if source_name not in SOURCE_REGISTRY:
            print(f"  ! unknown source: {source_name}, skipping")
            continue
        run_id = models.start_scrape_run(conn, source_name)
        cls = SOURCE_REGISTRY[source_name]
        src = cls(**{k: v for k, v in source_cfg.items() if k != "enabled"})
        try:
            candidates = list(src.fetch())
            models.finish_scrape_run(conn, run_id, len(candidates), 0)
            all_candidates.extend(candidates)
            summary.by_source[source_name] = len(candidates)
        except Exception as e:  # noqa: BLE001
            models.finish_scrape_run(conn, run_id, 0, 0, error=str(e))
            print(f"  ! {source_name} failed: {e}")

    summary.candidates_found = len(all_candidates)

    # Score, filter, dedupe, cap
    scored: list[tuple[int, Candidate]] = []
    for c in all_candidates:
        if models.find_by_url(conn, c.url):
            summary.duplicates_skipped += 1
            continue
        s = interest_score(c, interests, blocklist)
        if s < 0:  # blocklist hit
            summary.blocked += 1
            continue
        if s < min_match:
            continue
        scored.append((s, c))

    # Best matches first, capped at max_total
    scored.sort(key=lambda x: -x[0])
    scored = scored[:max_total]

    for _, c in scored:
        models.insert_project(
            conn,
            models.Project(
                title=c.title,
                description=c.description,
                source=c.source,
                source_url=c.url,
                status=models.STATUS_CANDIDATE,
                size=c.suggested_size,
                tags=c.tags,
                interest=5,
            ),
        )
        summary.new_inserted += 1

    return summary
