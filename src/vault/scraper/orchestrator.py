"""Scraper orchestrator — runs enabled sources, pre-filters, dedupes, inserts
into the inbox for review.

The keyword score is only a cheap pre-sort (and blocklist gate); the real
judgement happens in the review step. Returns a summary dict so the CLI can
show what happened.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from vault import inbox, models
from vault.config import Config
from vault.scraper.base import Candidate, Source, interest_score
from vault.scraper.sources.devto import DevTo
from vault.scraper.sources.feeds import Feeds
from vault.scraper.sources.github_trending import GitHubTrending
from vault.scraper.sources.hackernews import HackerNews

SOURCE_REGISTRY: dict[str, type[Source]] = {
    "github_trending": GitHubTrending,
    "hackernews": HackerNews,
    "devto": DevTo,
    "feeds": Feeds,
}


@dataclass
class RunSummary:
    candidates_found: int = 0
    new_inserted: int = 0
    duplicates_skipped: int = 0
    blocked: int = 0
    below_threshold: int = 0
    expired: int = 0
    by_source: dict[str, int] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    # Filled on dry runs: what would have been inserted.
    preview: list[tuple[int, Candidate]] = field(default_factory=list)


def candidate_meta(c: Candidate) -> dict:
    meta = dict(c.raw or {})
    if c.suggested_size:
        meta["suggested_size"] = c.suggested_size
    return meta


def _fair_cap(scored: list[tuple[int, Candidate]], max_total: int) -> list[tuple[int, Candidate]]:
    """Best matches first, but taken round-robin across sources so a tag-heavy
    source (dev.to) can't crowd out one with sparse text (HN titles)."""
    by_source: dict[str, list[tuple[int, Candidate]]] = {}
    for s, c in sorted(scored, key=lambda x: -x[0]):
        by_source.setdefault(c.source, []).append((s, c))
    out: list[tuple[int, Candidate]] = []
    queues = list(by_source.values())
    while len(out) < max_total and any(queues):
        for q in queues:
            if q and len(out) < max_total:
                out.append(q.pop(0))
    return out


def run_weekly_scrape(
    conn: sqlite3.Connection, cfg: Config, *, dry_run: bool = False
) -> RunSummary:
    """Run all enabled sources, filter, dedupe, insert into the inbox."""
    summary = RunSummary()
    max_total = cfg.scraping.max_candidates_per_week
    min_match = cfg.scraping.min_interest_match

    interests = cfg.interests.topics
    blocklist = cfg.interests.blocklist

    all_candidates: list[Candidate] = []
    origin: dict[int, str] = {}  # id(candidate) -> registry source name
    run_ids: dict[str, int] = {}

    for source_name, source_cfg in cfg.scraping.sources.items():
        if not source_cfg.get("enabled", False):
            continue
        if source_name not in SOURCE_REGISTRY:
            summary.errors[source_name] = "unknown source"
            continue
        run_id = None if dry_run else models.start_scrape_run(conn, source_name)
        cls = SOURCE_REGISTRY[source_name]
        try:
            src = cls(**{k: v for k, v in source_cfg.items() if k != "enabled"})
            candidates = list(src.fetch())
            all_candidates.extend(candidates)
            origin.update({id(c): source_name for c in candidates})
            summary.by_source[source_name] = len(candidates)
            # Multi-feed sources report per-feed failures without raising.
            for sub, err in getattr(src, "errors", {}).items():
                summary.errors[f"{source_name}:{sub}"] = err
            if run_id is not None:
                run_ids[source_name] = run_id
        except Exception as e:  # noqa: BLE001
            summary.errors[source_name] = str(e)
            if run_id is not None:
                models.finish_scrape_run(conn, run_id, 0, 0, error=str(e))

    summary.candidates_found = len(all_candidates)

    # Score, filter, dedupe (against inbox, projects and this batch), cap
    scored: list[tuple[int, Candidate]] = []
    seen: set[str] = set()
    for c in all_candidates:
        norm = inbox.normalize_url(c.url)
        if not c.url or norm in seen or inbox.is_known_url(conn, c.url):
            summary.duplicates_skipped += 1
            continue
        seen.add(norm)
        s = interest_score(c, interests, blocklist)
        if s < 0:  # blocklist hit
            summary.blocked += 1
            continue
        if s < min_match:
            summary.below_threshold += 1
            continue
        scored.append((s, c))

    scored = _fair_cap(scored, max_total)

    inserted_by_source: dict[str, int] = {}
    if dry_run:
        summary.preview = scored
    else:
        for s, c in scored:
            _, created = inbox.add_item(
                conn,
                url=c.url,
                title=c.title,
                description=c.description,
                source=c.source,
                tags=c.tags,
                meta=candidate_meta(c),
                prefilter_score=s,
            )
            if created:
                summary.new_inserted += 1
                src_name = origin.get(id(c), c.source)
                inserted_by_source[src_name] = inserted_by_source.get(src_name, 0) + 1

    if not dry_run:
        summary.expired = inbox.expire_with_config(conn, cfg)

    for source_name, run_id in run_ids.items():
        models.finish_scrape_run(
            conn,
            run_id,
            summary.by_source.get(source_name, 0),
            inserted_by_source.get(source_name, 0),
        )

    return summary
