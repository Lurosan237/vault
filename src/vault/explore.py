"""Explore — news on subjects outside your interests.

Each subject in explore.subjects gets fresh headlines from Google News (RSS,
no key). From the app you can add a subject to your interests (it starts
counting in scraping and reviews) or drop a headline into the inbox.

Config edits are done on the YAML text so your comments survive.
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import requests

from vault.config import Config
from vault.scraper.sources.feeds import parse_feed

GOOGLE_NEWS = "https://news.google.com/rss/search"
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) vault-explore/0.2"}
_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def fetch_subject(subject: str, take: int = 4, days: int = 2) -> list[dict[str, Any]]:
    r = requests.get(
        GOOGLE_NEWS,
        params={"q": f"{subject} when:{days}d", "hl": "en-US", "gl": "US", "ceid": "US:en"},
        headers=_UA, timeout=15,
    )
    r.raise_for_status()
    out = []
    for e in parse_feed(r.content)[:take]:
        # Google News titles look like "Headline - Publisher".
        title, _, source = e["title"].rpartition(" - ")
        out.append({
            "title": title or e["title"],
            "source": source if title else "",
            "url": e["link"],
            "published": e["published"].isoformat() if e["published"] else None,
        })
    return out


def explore(cfg: Config, *, refresh: bool = False) -> dict[str, Any]:
    ttl = cfg.explore.cache_minutes * 60
    subjects = cfg.explore.subjects
    now = time.time()

    def one(subject: str) -> dict[str, Any]:
        hit = _cache.get(subject.lower())
        if hit and not refresh and now - hit[0] < ttl:
            return {"subject": subject, "items": hit[1]}
        try:
            items = fetch_subject(subject, take=cfg.explore.per_subject)
            _cache[subject.lower()] = (now, items)
            return {"subject": subject, "items": items}
        except Exception as e:  # noqa: BLE001 — one subject failing shouldn't blank the page
            return {"subject": subject, "items": hit[1] if hit else [], "error": str(e)[:160]}

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(one, subjects))
    topics = set(cfg.interests.topics)
    for r in results:
        r["in_interests"] = r["subject"].lower() in topics
    return {"subjects": results}


# ----- config text edits ----------------------------------------------------

def _block_list_span(lines: list[str], section: str, key: str) -> tuple[int, int, str] | None:
    """(insert_at, key_line, item_indent) for a `section:\\n  key:\\n    - x` list."""
    sec = next((i for i, l in enumerate(lines) if re.match(rf"^{re.escape(section)}:\s*(#.*)?$", l)), None)
    if sec is None:
        return None
    k = next((i for i in range(sec + 1, len(lines))
              if re.match(rf"^\s+{re.escape(key)}:\s*(#.*)?$", lines[i])), None)
    if k is None:
        return None
    indent = None
    end = k + 1
    for i in range(k + 1, len(lines)):
        m = re.match(r"^(\s+)- ", lines[i])
        if m:
            indent, end = m.group(1), i + 1
        elif lines[i].strip() and not lines[i].lstrip().startswith("#"):
            break
    key_indent = re.match(r"^(\s*)", lines[k]).group(1)
    return end, k, indent or key_indent + "  "


def add_list_item(path: Path, section: str, key: str, value: str) -> bool:
    """Append `value` to a block list in config.yaml; creates the section if
    missing. Returns False if it was already there."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    span = _block_list_span(lines, section, key)
    if span is None:
        lines += ["", f"{section}:", f"  {key}:", f"    - {value}"]
    else:
        end, k, indent = span
        existing = [l.strip()[2:].strip().strip("'\"").lower() for l in lines[k + 1:end] if l.strip().startswith("- ")]
        if value.lower() in existing:
            return False
        lines.insert(end, f"{indent}- {value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return True


def remove_list_item(path: Path, section: str, key: str, value: str) -> bool:
    lines = path.read_text(encoding="utf-8").splitlines()
    span = _block_list_span(lines, section, key)
    if span is None:
        return False
    end, k, _ = span
    for i in range(k + 1, end):
        if lines[i].strip()[2:].strip().strip("'\"").lower() == value.lower():
            del lines[i]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return True
    return False


def clean_topic(s: str) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip().lower())
    if not s or len(s) > 40 or not re.fullmatch(r"[a-z0-9][a-z0-9 +#.\-]*", s):
        raise ValueError("a subject is 1-40 letters, numbers, spaces or + # . -")
    return s


def add_interest(cfg: Config, config_path: Path, topic: str) -> bool:
    topic = clean_topic(topic)
    added = add_list_item(config_path, "interests", "topics", topic)
    if topic not in cfg.interests.topics:
        cfg.interests.topics.append(topic)
    return added


def add_subject(cfg: Config, config_path: Path, subject: str) -> bool:
    subject = clean_topic(subject)
    if subject not in [s.lower() for s in cfg.explore.subjects]:
        if not any(l.startswith("explore:") for l in config_path.read_text(encoding="utf-8").splitlines()):
            # First edit: write out the defaults too, so the file is the source of truth.
            for s in cfg.explore.subjects:
                add_list_item(config_path, "explore", "subjects", s)
        cfg.explore.subjects.append(subject)
    return add_list_item(config_path, "explore", "subjects", subject)


def remove_subject(cfg: Config, config_path: Path, subject: str) -> bool:
    subject = subject.strip().lower()
    if not any(l.startswith("explore:") for l in config_path.read_text(encoding="utf-8").splitlines()):
        for s in cfg.explore.subjects:
            add_list_item(config_path, "explore", "subjects", s)
    cfg.explore.subjects[:] = [s for s in cfg.explore.subjects if s.lower() != subject]
    return remove_list_item(config_path, "explore", "subjects", subject)
