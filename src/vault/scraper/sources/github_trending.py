"""GitHub Trending — https://github.com/trending

Scrapes the public trending page. No auth needed.
"""

from __future__ import annotations

from typing import Iterable

from bs4 import BeautifulSoup

from vault.scraper.base import Candidate, Source


class GitHubTrending(Source):
    name = "github_trending"

    def __init__(self, languages: list[str] | None = None, since: str = "weekly"):
        super().__init__()
        # since: daily | weekly | monthly
        self.languages = [l.lower() for l in (languages or [])]
        self.since = since

    def _url(self, lang: str | None) -> str:
        base = "https://github.com/trending"
        if lang:
            base += f"/{lang}"
        if self.since:
            base += f"?since={self.since}"
        return base

    def fetch(self) -> Iterable[Candidate]:
        langs = self.languages or [None]
        for lang in langs:
            url = self._url(lang)
            r = self.session.get(url, timeout=15)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            for article in soup.select("article.Box-row"):
                a = article.select_one("h2 a")
                if not a:
                    continue
                # href looks like /owner/repo
                href = a.get("href", "").strip()
                if not href.startswith("/"):
                    continue
                repo_url = f"https://github.com{href}"
                title = a.get_text(strip=True).replace("\n", "").replace(" ", "")

                desc_el = article.select_one("p.col-9, p.my-1")
                description = desc_el.get_text(strip=True) if desc_el else ""

                # language tag
                lang_el = article.select_one("span[itemprop='programmingLanguage']")
                lang_text = lang_el.get_text(strip=True) if lang_el else (lang or "")

                # Stars
                stars_el = article.select_one("a[href$='/stargazers']")
                stars = stars_el.get_text(strip=True) if stars_el else ""

                # Try to suggest a size from description keywords (very rough)
                suggested = _guess_size(description, title)

                tags = []
                if lang_text:
                    tags.append(lang_text.lower())
                if stars:
                    tags.append(f"stars:{stars}")

                yield Candidate(
                    title=title or repo_url,
                    description=description,
                    url=repo_url,
                    source=self.name,
                    tags=tags,
                    suggested_size=suggested,
                    raw={"language": lang_text, "stars": stars},
                )


_SIZE_HINTS = {
    "weekend": ("cli", "tool", "script", "snippet", "one-liner", "plugin"),
    "month": ("library", "framework", "api", "service", "app", "bot"),
    "long_haul": ("platform", "engine", "infrastructure", "distributed", "compiler", "os"),
}


def _guess_size(*texts: str) -> str | None:
    blob = " ".join(t.lower() for t in texts)
    for size, words in _SIZE_HINTS.items():
        if any(w in blob for w in words):
            return size
    return None
