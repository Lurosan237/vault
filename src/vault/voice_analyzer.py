"""Voice analyzer — extracts style signals from the user's voice samples.

Computes a VoiceProfile that downstream post generators use to mimic the voice
without needing an LLM. The signals are deliberately simple counts and ratios
— good enough to keep the rule-based generator on-voice.

If an LLM backend is plugged in later (Ollama / OpenAI / Anthropic), the same
VoiceProfile is passed as system context, so this analyzer is the canonical
source of truth for "what does this person sound like".
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

# Words that, when present, are strong voice signals. (Mild swear set for the
# "swearing is allowed" rule — we count frequency, not censor.)
_MILD_SWEARS = {"fuck", "fucking", "shit", "damn", "hell", "sucks", "hate", "crap"}
_SELF_DEPRECATION = (
    "i learned",
    "i feel like",
    "i didn't",
    "i'm not",
    "i just",
    "self taught",
    "noob",
    "beginner",
    "lack of experience",
    "didn't go as smoothly",
    "honestly",
)
_LINKEDIN_TROPES = (
    "humbled",
    "thrilled",
    "honored",
    "grateful",
    "blessed",
    "excited to announce",
    "inner leader",
    "drop a",
    "let's connect",
    "rocket",
    "game-changer",
    "synergy",
    "thought leader",
)
_FILLER_OPENERS = ("so", "anyway", "well", "alright", "now")
_RECAP_OPENERS = ("here i am again", "i'm back", "long time", "back again")


@dataclass
class VoiceProfile:
    """Style signals extracted from the user's voice samples."""

    sample_count: int = 0
    total_chars: int = 0
    avg_post_length: float = 0.0
    avg_sentence_length: float = 0.0

    # Punctuation signals
    em_dash_count: int = 0
    ellipsis_count: int = 0
    question_count: int = 0
    exclamation_count: int = 0
    comma_density: float = 0.0

    # Voice signals
    swear_count: int = 0
    self_deprecation_count: int = 0
    subversion_count: int = 0  # "X.... No its not Y" type moves
    linkedin_trope_hits: int = 0  # should be 0 — these are anti-signals

    # Recurring motifs
    uses_hey_guys: bool = False
    uses_here_i_am_again: bool = False
    uses_see_you_next_time: bool = False
    uses_still_hate: bool = False
    common_openers: list[str] = field(default_factory=list)
    common_signoffs: list[str] = field(default_factory=list)

    # Lowercase casual style
    lowercase_i_ratio: float = 0.0  # how often "i" appears instead of "I"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "VoiceProfile":
        return cls(**d)

    def summary(self) -> str:
        """Human-readable summary for the CLI."""
        lines = [
            f"samples       : {self.sample_count}",
            f"avg length    : {self.avg_post_length:.0f} chars",
            f"avg sentence  : {self.avg_sentence_length:.1f} words",
            f"em-dashes     : {self.em_dash_count}",
            f"ellipses      : {self.ellipsis_count}",
            f"swear count   : {self.swear_count}",
            f"self-deprec   : {self.self_deprecation_count}",
            f"subversions   : {self.subversion_count}",
            f"linkedin tropes hit: {self.linkedin_trope_hits}  (want: 0)",
        ]
        motifs = []
        if self.uses_hey_guys:
            motifs.append("hey guys")
        if self.uses_here_i_am_again:
            motifs.append("here i am again")
        if self.uses_see_you_next_time:
            motifs.append("see you next time")
        if self.uses_still_hate:
            motifs.append("still hate [linkedin]")
        if motifs:
            lines.append(f"recurring motifs: {', '.join(motifs)}")
        if self.common_openers:
            lines.append(f"common openers  : {', '.join(self.common_openers[:5])}")
        if self.common_signoffs:
            lines.append(f"common signoffs : {', '.join(self.common_signoffs[:5])}")
        return "\n".join(lines)


# ----- sentence / signal extraction ----------------------------------------

_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Za-z])|\n\n+")
_WORD_RE = re.compile(r"\b[\w']+\b")


def _sentences(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return []
    return [s.strip() for s in _SENT_SPLIT.split(text) if s.strip()]


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text)


def _count_occurrences(haystack_lower: str, needle_lower: str) -> int:
    return haystack_lower.count(needle_lower)


def _detect_subversions(sentences: list[str]) -> int:
    """Count the "X.... No its not the case" type moves.

    Heuristic: a sentence ending with '....' followed within 2 sentences by a
    sentence starting with 'no' / 'nope' / 'jk' / 'not' that negates or
    pivots. Good enough.
    """
    n = 0
    for i, s in enumerate(sentences[:-1]):
        if s.rstrip().endswith("...."):
            tail = " ".join(sentences[i + 1 : i + 3]).lower().lstrip()
            if tail.startswith(("no", "nope", "jk", "not ", "actually", "sorry")):
                n += 1
    return n


def _common_openers(sentences: list[str], n: int = 5) -> list[str]:
    """First 2 words of sentences, frequency-sorted."""
    from collections import Counter

    c: Counter = Counter()
    for s in sentences:
        ws = _words(s.lower())
        if len(ws) >= 2:
            c[" ".join(ws[:2])] += 1
        elif len(ws) == 1:
            c[ws[0]] += 1
    return [w for w, _ in c.most_common(n)]


def _common_signoffs(sentences: list[str], n: int = 5) -> list[str]:
    """Last 3-4 words of the final sentence of each sample."""
    from collections import Counter

    # This is a per-sample signal. Caller passes a list of post texts, not
    # sentence lists — see analyze() below.
    raise NotImplementedError("use analyze_posts() instead")


# ----- public API -----------------------------------------------------------

def analyze_posts(posts: Iterable[str]) -> VoiceProfile:
    """Compute the VoiceProfile from a sequence of full post texts."""
    posts = [p for p in posts if p and p.strip()]
    if not posts:
        return VoiceProfile()

    p = VoiceProfile()
    p.sample_count = len(posts)
    p.total_chars = sum(len(x) for x in posts)
    p.avg_post_length = p.total_chars / p.sample_count

    all_sentences: list[str] = []
    joined = "\n\n".join(posts).lower()

    for post in posts:
        sents = _sentences(post)
        all_sentences.extend(sents)

    # Sentence length in words
    sent_word_counts = [len(_words(s)) for s in all_sentences if _words(s)]
    p.avg_sentence_length = (
        sum(sent_word_counts) / len(sent_word_counts) if sent_word_counts else 0
    )

    # Punctuation
    p.em_dash_count = joined.count("—") + joined.count(" -- ")
    p.ellipsis_count = joined.count("....") + joined.count("…")
    p.question_count = sum(1 for s in all_sentences if s.rstrip().endswith("?"))
    p.exclamation_count = sum(1 for s in all_sentences if s.rstrip().endswith("!"))
    total_words = sum(sent_word_counts) or 1
    p.comma_density = joined.count(",") / total_words

    # Voice signals
    p.swear_count = sum(_count_occurrences(joined, s) for s in _MILD_SWEARS)
    p.self_deprecation_count = sum(joined.count(phrase) for phrase in _SELF_DEPRECATION)
    p.subversion_count = _detect_subversions(all_sentences)
    p.linkedin_trope_hits = sum(joined.count(t) for t in _LINKEDIN_TROPES)

    # Motifs
    p.uses_hey_guys = "hey guys" in joined
    p.uses_here_i_am_again = any(joined.count(o) > 0 for o in _RECAP_OPENERS)
    p.uses_see_you_next_time = "see you next time" in joined
    p.uses_still_hate = "still hate" in joined

    # Common openers
    p.common_openers = _common_openers(all_sentences)

    # Common signoffs: last 3 words of each post, frequency-sorted
    from collections import Counter

    signoff_counter: Counter = Counter()
    for post in posts:
        last_sents = _sentences(post)
        if not last_sents:
            continue
        last = last_sents[-1]
        ws = _words(last.lower())
        if len(ws) >= 3:
            signoff_counter[" ".join(ws[-3:])] += 1
        elif ws:
            signoff_counter[" ".join(ws)] += 1
    p.common_signoffs = [w for w, _ in signoff_counter.most_common(5)]

    # Lowercase i (vs proper I)
    i_count = joined.count(" i ") + (joined.startswith("i ") and 1 or 0)
    I_count = joined.count(" i ") == 0 and joined.count(" I ") or 0
    # Simpler: count standalone " i " vs " I " globally
    i_lower = len(re.findall(r"\bi\b", joined))
    I_upper = len(re.findall(r"\bI\b", joined))
    total = i_lower + I_upper
    p.lowercase_i_ratio = (i_lower / total) if total else 0.0

    return p


def load_samples_from_db(conn: sqlite3.Connection) -> list[str]:
    """Read all voice samples from the DB."""
    rows = conn.execute("SELECT content FROM voice_samples ORDER BY created_at ASC").fetchall()
    return [r["content"] for r in rows]


def save_profile(profile: VoiceProfile, path: str | Path) -> None:
    """Persist the profile as JSON for the generator to use."""
    import json

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(profile.to_dict(), f, indent=2)


def load_profile(path: str | Path) -> VoiceProfile | None:
    """Load a previously saved profile, or None if missing."""
    import json

    p = Path(path)
    if not p.exists():
        return None
    with p.open() as f:
        return VoiceProfile.from_dict(json.load(f))
