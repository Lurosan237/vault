"""RSS / Atom feeds — Reddit, newsletters, blogs, YouTube channels, Product Hunt.

Configured as a list under scraping.sources.feeds.feeds; each feed has a name
(the inbox source becomes "feed:<name>"), url, and optional take (max items
per run), max_age_hours, and tags. Runs inside `vault scrape`, so the daily
review collects them with nothing else needing to be running.
"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Iterable

from vault.scraper.base import Candidate, Source

# Reddit and some feed hosts reject generic python user agents.
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) vault-feeds/0.2"
_ATOM = "{http://www.w3.org/2005/Atom}"
_MEDIA = "{http://search.yahoo.com/mrss/}"
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _text(s: str | None) -> str:
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", s or "")).strip()


def _find(el: ET.Element, path: str) -> str | None:
    """Text of a child including nested markup (xhtml titles), or None."""
    child = el.find(path)
    return None if child is None else "".join(child.itertext())


def _when(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)  # RSS: RFC 822
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))  # Atom: ISO 8601
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def parse_feed(xml: bytes) -> list[dict]:
    """Entries as {title, link, summary, published, author}, in feed order."""
    root = ET.fromstring(xml)
    out: list[dict] = []
    if root.tag == f"{_ATOM}feed":
        for e in root.findall(f"{_ATOM}entry"):
            link = ""
            for l in e.findall(f"{_ATOM}link"):
                if l.get("rel", "alternate") == "alternate":
                    link = l.get("href", "")
                    break
            summary = (
                _find(e, f"{_ATOM}summary")
                or _find(e, f"{_ATOM}content")
                or _find(e, f"{_MEDIA}group/{_MEDIA}description")  # YouTube
                or ""
            )
            out.append({
                "title": _text(_find(e, f"{_ATOM}title")),
                "link": link,
                "summary": _text(summary),
                "published": _when(_find(e, f"{_ATOM}published") or _find(e, f"{_ATOM}updated")),
                "author": _text(_find(e, f"{_ATOM}author/{_ATOM}name")),
            })
        return out
    for it in root.iter("item"):  # RSS 2.0
        out.append({
            "title": _text(_find(it, "title")),
            "link": (_find(it, "link") or "").strip(),
            "summary": _text(_find(it, "description")),
            "published": _when(_find(it, "pubDate")),
            "author": _text(_find(it, "{http://purl.org/dc/elements/1.1/}creator") or _find(it, "author")),
        })
    return out


class Feeds(Source):
    name = "feeds"

    def __init__(self, feeds: list[dict] | None = None, max_age_hours: int = 30, pause: float = 1.0):
        super().__init__()
        self.session.headers["User-Agent"] = _UA
        self.session.headers["Accept"] = "application/rss+xml, application/atom+xml, application/xml, text/xml"
        self.feeds = feeds or []
        self.max_age_hours = max_age_hours
        self.pause = pause
        self.errors: dict[str, str] = {}

    def fetch(self) -> Iterable[Candidate]:
        now = datetime.now(timezone.utc)
        for i, f in enumerate(self.feeds):
            name = f.get("name") or f.get("url", "feed")
            if i and self.pause:
                time.sleep(self.pause)  # be polite; some hosts rate-limit bursts
            try:
                r = self.session.get(f["url"], timeout=20)
                r.raise_for_status()
                entries = parse_feed(r.content)
            except Exception as e:  # noqa: BLE001 — one bad feed mustn't stop the rest
                self.errors[name] = str(e)[:200]
                continue
            max_age = f.get("max_age_hours", self.max_age_hours)
            take = f.get("take", 5)
            kept = 0
            for e in entries:
                if kept >= take:
                    break
                if not e["link"] or re.match(r"(?i)^sponsor\b", e["title"]):
                    continue
                if e["published"] and (now - e["published"]).total_seconds() > max_age * 3600:
                    continue
                tags = list(f.get("tags", []))
                sub = re.search(r"reddit\.com/r/([^/]+)", e["link"])
                if sub:
                    tags.append(f"r/{sub.group(1).lower()}")
                kept += 1
                yield Candidate(
                    title=e["title"] or e["link"],
                    description=e["summary"][:600],
                    url=e["link"],
                    source=f"feed:{name}",
                    tags=tags,
                    raw={
                        "feed": name,
                        "published": e["published"].isoformat() if e["published"] else None,
                        "author": e["author"] or None,
                    },
                )
