"""dev.to — public API, no auth needed.

https://developers.forem.com/api/v1
"""

from __future__ import annotations

from typing import Iterable

from vault.scraper.base import Candidate, Source


class DevTo(Source):
    name = "devto"

    def __init__(self, tags: list[str] | None = None, max_items: int = 20, top_days: int = 7):
        super().__init__()
        self.tags = [t.lower() for t in (tags or [])]
        self.max_items = max_items
        self.top_days = top_days

    def fetch(self) -> Iterable[Candidate]:
        if self.tags:
            for tag in self.tags:
                yield from self._fetch_tag(tag)
        else:
            yield from self._fetch_top()

    def _fetch_tag(self, tag: str) -> Iterable[Candidate]:
        url = "https://dev.to/api/articles"
        params = {"tag": tag, "top": self.top_days, "per_page": min(self.max_items, 30)}
        r = self.session.get(url, params=params, timeout=15)
        r.raise_for_status()
        yield from self._parse(r.json(), tag)

    def _fetch_top(self) -> Iterable[Candidate]:
        url = "https://dev.to/api/articles"
        params = {"top": self.top_days, "per_page": min(self.max_items, 30)}
        r = self.session.get(url, params=params, timeout=15)
        r.raise_for_status()
        yield from self._parse(r.json(), None)

    def _parse(self, articles: list[dict], forced_tag: str | None) -> Iterable[Candidate]:
        for art in articles:
            title = art.get("title", "")
            url_ = art.get("url") or art.get("canonical_url") or ""
            description = art.get("description", "")
            tag_list = [t.lower() for t in art.get("tag_list", [])]
            if forced_tag and forced_tag not in tag_list:
                tag_list.append(forced_tag)
            reactions = art.get("positive_reactions_count", 0)
            yield Candidate(
                title=title,
                description=description or art.get("readable_publish_date", ""),
                url=url_,
                source=self.name,
                tags=tag_list + [f"reactions:{reactions}"],
                suggested_size=None,
                raw={"reactions": reactions, "author": art.get("user", {}).get("name", "")},
            )
