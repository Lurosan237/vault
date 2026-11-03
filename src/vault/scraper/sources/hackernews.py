"""HackerNews — uses the Algolia search API, no auth required.

https://hn.algolia.com/api
"""

from __future__ import annotations

from typing import Iterable

from vault.scraper.base import Candidate, Source


class HackerNews(Source):
    name = "hackernews"

    def __init__(self, min_score: int = 50, max_items: int = 30, tags: list[str] | None = None):
        super().__init__()
        self.min_score = min_score
        self.max_items = max_items
        self.tags = tags or []

    def fetch(self) -> Iterable[Candidate]:
        params = {
            "tags": "story",
            "numericFilters": f"points>={self.min_score}",
            "hitsPerPage": self.max_items,
        }
        # Filter to last 7 days so the weekly batch stays fresh
        import time

        last_week_ts = int(time.time()) - 7 * 24 * 3600
        params["numericFilters"] = f"points>={self.min_score},created_at_i>={last_week_ts}"

        url = "https://hn.algolia.com/api/v1/search"
        r = self.session.get(url, params=params, timeout=15)
        r.raise_for_status()
        data = r.json()
        for hit in data.get("hits", []):
            title = hit.get("title") or hit.get("story_title") or "(no title)"
            url_ = hit.get("url") or hit.get("story_url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}"
            points = hit.get("points", 0)
            num_comments = hit.get("num_comments", 0)
            author = hit.get("author", "")
            yield Candidate(
                title=title,
                description=f"HN post by {author} — {points} pts, {num_comments} comments",
                url=url_,
                source=self.name,
                tags=["hn", f"pts:{points}"],
                suggested_size=None,
                raw={"points": points, "comments": num_comments, "author": author},
            )
