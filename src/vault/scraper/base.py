"""Scraper base class + Candidate type."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Iterable

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


@dataclass
class Candidate:
    title: str
    description: str
    url: str
    source: str
    tags: list[str] = field(default_factory=list)
    suggested_size: str | None = None  # weekend / month / long_haul
    raw: dict | None = None  # source-specific extras


class Source(ABC):
    """One scrapable source (github trending, hn, devto, etc.)."""

    name: str = "base"

    def __init__(self, session: requests.Session | None = None):
        self.session = session or make_session()

    @abstractmethod
    def fetch(self) -> Iterable[Candidate]: ...


def make_session() -> requests.Session:
    """requests session with retries + a polite user-agent."""
    s = requests.Session()
    s.headers.update(
        {
            "User-Agent": "vault/0.1 (+https://github.com/you/vault) python-requests",
            "Accept": "text/html,application/json",
        }
    )
    retry = Retry(
        total=3,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET", "HEAD"]),
    )
    adapter = HTTPAdapter(max_retries=retry)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s


# Lightweight interest matching — keyword hit in title+description+tags.
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9+#.\-]*")


def tokenize(text: str) -> set[str]:
    return {m.group(0) for m in _WORD_RE.finditer(text.lower())}


def interest_score(
    candidate: Candidate,
    interests: list[str],
    blocklist: list[str],
) -> int:
    """Number of interest keywords that match. Blocklist subtracts 10 each."""
    haystack = " ".join(
        [candidate.title, candidate.description, " ".join(candidate.tags)]
    ).lower()
    tokens = tokenize(haystack)
    score = sum(1 for t in interests if t in tokens or t in haystack)
    for b in blocklist:
        if b in haystack:
            score -= 10
    return score
