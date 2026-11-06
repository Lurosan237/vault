"""Post generator — orchestrates: build prompt → call LLM → clean → score.

Default backend: Ollama (local, free). Falls back to the template backend if
Ollama isn't reachable, with a clear warning. The voice samples are passed
into the user prompt so the LLM can mimic the style directly — this is the
key trick for making a 7-8B model usable for voice cloning.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Optional

from vault import models
from vault.llm_backend import (
    LLMBackend,
    OllamaBackend,
    TemplateBackend,
    VOICE_SYSTEM_PROMPT,
    build_template_user_prompt,
    build_user_prompt,
    clean_llm_response,
    get_backend,
)
from vault.voice_analyzer import VoiceProfile, load_samples_from_db

# Words/phrases that should NEVER appear in a generated post. We post-process
# to strip them rather than rely on the prompt alone — defense in depth.
_FORBIDDEN_PATTERNS: list[re.Pattern] = [
    re.compile(r"[\U0001F300-\U0001FAFF\U00002600-\U000027BF]"),  # emoji ranges
    re.compile(r"#\w+"),                                            # hashtags
    re.compile(r"\b(I'm (?:thrilled|honored|humbled|excited) to (?:announce|share))\b", re.I),
    re.compile(r"\b(drop a .* in the comments?)\b", re.I),
    re.compile(r"\b(let'?s connect)\b", re.I),
    re.compile(r"\b(game[- ]?changer)\b", re.I),
    re.compile(r"\b(thought leader)\b", re.I),
    re.compile(r"\b(blessed to)\b", re.I),
    re.compile(r"\b(Big news!)\b", re.I),
]


@dataclass
class GeneratedDraft:
    text: str
    template: str
    backend: str
    confidence: float
    notes: str = ""
    voice_score: Optional[float] = None
    fallback_used: bool = False


# ---------------------------------------------------------------------------
# Sanitization
# ---------------------------------------------------------------------------

def sanitize(text: str) -> str:
    """Strip emojis, hashtags, and the most cringe LinkedIn-isms."""
    if not text:
        return ""
    out = text
    for pat in _FORBIDDEN_PATTERNS:
        out = pat.sub("", out)
    # Collapse double spaces left by removals, but keep line breaks: LinkedIn
    # posts live or die by their paragraphs.
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"[ \t]+([.,!?])", r"\1", out)
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n[ \t]+", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def score_against_profile(text: str, profile: VoiceProfile) -> float:
    """Heuristic 0-1 score of how well the draft matches the voice profile."""
    if not text:
        return 0.0
    lower = text.lower()
    score = 0.5  # baseline

    if profile.uses_hey_guys and "hey guys" in lower:
        score += 0.08
    if profile.uses_see_you_next_time and "see you next time" in lower:
        score += 0.08
    if profile.uses_here_i_am_again and "here i am again" in lower:
        score += 0.05
    if profile.uses_still_hate and "still hate" in lower:
        score += 0.05

    if 400 < len(text) < 1600:
        score += 0.05
    elif len(text) > 2200:
        score -= 0.1

    if profile.swear_count > 0 and re.search(r"\b(fuck|shit|damn|hate|sucks)\b", lower):
        score += 0.04
    if profile.self_deprecation_count > 0 and re.search(
        r"\b(i learned|i feel like|didn't go as smoothly|self taught|honestly)\b", lower
    ):
        score += 0.04

    if "🚀" in text or "let's connect" in lower or "#" in text:
        score -= 0.2

    return max(0.0, min(1.0, score))


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------

def _resolve_backend(backend_name: str, profile: VoiceProfile, kwargs: dict) -> LLMBackend:
    if backend_name == "template":
        return TemplateBackend(profile=profile, **kwargs)
    return get_backend(backend_name, profile=profile, **kwargs)


def generate_draft(
    conn: sqlite3.Connection,
    project: models.Project,
    profile: VoiceProfile,
    *,
    post_type: str = "project_milestone",
    backend_name: str = "ollama",
    backend_kwargs: Optional[dict] = None,
    allow_fallback: bool = True,
) -> GeneratedDraft:
    """Generate a draft post.

    If `allow_fallback=True` and the primary backend is Ollama but it's
    unreachable, falls back to the template backend with `fallback_used=True`
    on the result.
    """
    backend_kwargs = backend_kwargs or {}
    backend = _resolve_backend(backend_name, profile, backend_kwargs)
    fallback_used = False
    error: Optional[str] = None

    # Build the prompt. LLM backends get the full prompt with samples;
    # template backend gets a minimal one it can parse back.
    if isinstance(backend, TemplateBackend):
        user_prompt = build_template_user_prompt(post_type, project)
    else:
        samples = load_samples_from_db(conn)
        user_prompt = build_user_prompt(post_type, project, samples, profile)

    # Try the backend. If it fails AND fallback is allowed, try template.
    raw = ""
    try:
        raw = backend.generate(VOICE_SYSTEM_PROMPT, user_prompt)
    except Exception as e:  # noqa: BLE001
        error = str(e)
        if allow_fallback and backend_name != "template":
            fallback = TemplateBackend(profile=profile, seed=42)
            samples = load_samples_from_db(conn)
            user_prompt = build_template_user_prompt(post_type, project)
            try:
                raw = fallback.generate(VOICE_SYSTEM_PROMPT, user_prompt)
                backend = fallback
                backend_name = "template"
                fallback_used = True
            except Exception as e2:  # noqa: BLE001
                raise RuntimeError(
                    f"primary backend failed: {e}; fallback also failed: {e2}"
                ) from e2
        else:
            raise

    # LLM responses get an extra cleaning pass; templates don't (they're
    # already clean — sanitizing them could over-strip).
    if isinstance(backend, TemplateBackend):
        cleaned = sanitize(raw)
    else:
        cleaned = sanitize(clean_llm_response(raw))

    score = score_against_profile(cleaned, profile)

    template_name = post_type if isinstance(backend, TemplateBackend) else "llm"
    notes = f"post_type={post_type}"
    if error and fallback_used:
        notes += f" | fallback_used: {error[:80]}"

    return GeneratedDraft(
        text=cleaned,
        template=template_name,
        backend=backend.name,
        confidence=score,
        notes=notes,
        voice_score=score,
        fallback_used=fallback_used,
    )


def save_draft(
    conn: sqlite3.Connection,
    project: models.Project,
    gen: GeneratedDraft,
) -> int:
    """Insert the draft into the review queue."""
    return models.insert_draft(
        conn,
        project_id=project.id,
        content=gen.text,
        voice_score=gen.voice_score,
        notes=f"backend={gen.backend},template={gen.template},{gen.notes}",
    )
