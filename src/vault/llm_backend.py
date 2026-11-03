"""LLM backends.

The post generator calls a backend to produce the raw draft text. Default is
Ollama (local, free) because the user doesn't have a paid API and templates
felt too collagy. The TemplateBackend is kept as a no-LLM fallback.

Ollama uses /api/chat with the actual voice samples as few-shot examples in
the user prompt — this is the trick that makes 7-8B models actually mimic a
voice instead of producing generic "professional LinkedIn" mush.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from typing import Optional

from vault.voice_analyzer import VoiceProfile


def _try_import(name: str):
    try:
        return __import__(name)
    except ImportError:
        return None


class LLMBackend(ABC):
    """Abstract LLM backend."""

    name: str = "base"

    @abstractmethod
    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 900,
        temperature: float = 0.9,
    ) -> str: ...

    def health_check(self) -> tuple[bool, str]:
        """Return (ok, message). Backends override if they can probe."""
        return True, "no health check implemented"


# ----- Ollama (default) -----------------------------------------------------

class OllamaBackend(LLMBackend):
    """Local LLM via Ollama. Free, runs on your machine.

    Setup:
        # macOS / Linux
        curl -fsSL https://ollama.com/install.sh | sh
        ollama serve &                       # runs on localhost:11434
        ollama pull qwen2.5:7b               # or llama3.1:8b, mistral, gemma2, etc.

    Then in config.yaml:
        linkedin:
          llm_backend: ollama
          ollama_model: qwen2.5:7b
    """

    name = "ollama"

    def __init__(self, model: str = "qwen2.5:7b", base_url: str = "http://localhost:11434", profile: Optional[VoiceProfile] = None):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.profile = profile  # accepted for interface compat; unused
        self._requests = _try_import("requests")

    def health_check(self) -> tuple[bool, str]:
        if self._requests is None:
            return False, "requests not installed (pip install requests)"
        try:
            r = self._requests.get(f"{self.base_url}/api/tags", timeout=3)
            r.raise_for_status()
            models = [m["name"] for m in r.json().get("models", [])]
            if not models:
                return False, f"ollama is up but no models pulled. run: ollama pull {self.model}"
            if not any(self.model in m for m in models):
                return False, (
                    f"ollama is up but '{self.model}' is not pulled. "
                    f"available: {', '.join(models[:5])}. "
                    f"run: ollama pull {self.model}"
                )
            return True, f"ollama up, {len(models)} model(s) available, using {self.model}"
        except Exception as e:  # noqa: BLE001
            return False, (
                f"cannot reach ollama at {self.base_url} ({e}). "
                "is it running? try: ollama serve"
            )

    def list_models(self) -> list[str]:
        if self._requests is None:
            return []
        try:
            r = self._requests.get(f"{self.base_url}/api/tags", timeout=3)
            r.raise_for_status()
            return [m["name"] for m in r.json().get("models", [])]
        except Exception:  # noqa: BLE001
            return []

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 900,
        temperature: float = 0.9,
    ) -> str:
        if self._requests is None:
            raise RuntimeError("install requests: pip install requests")
        # /api/chat is the recommended path for instruction following
        r = self._requests.post(
            f"{self.base_url}/api/chat",
            json={
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "stream": False,
                "options": {
                    "temperature": temperature,
                    "num_predict": max_tokens,
                    # small repetition penalty helps avoid the "see you next time.
                    # anyway. see you next time" loop
                    "repeat_penalty": 1.1,
                },
            },
            timeout=180,
        )
        r.raise_for_status()
        data = r.json()
        return data.get("message", {}).get("content", "")


# ----- Mock backend (testing) -----------------------------------------------

class MockBackend(LLMBackend):
    """Echoes back a canned response, for tests + demos.

    The response simulates what a real LLM might say — slightly imperfect,
    so we can verify the cleaning logic works.
    """

    name = "mock"

    def __init__(self, profile: Optional[VoiceProfile] = None, response: str = ""):
        self.profile = profile
        self.response = response or self._default_response()

    def _default_response(self) -> str:
        return (
            "Here's a draft in your voice:\n\n"
            "Hey guys, wanted to share something I've been working on. "
            "It's basically me fighting with a CLI todo app for the past few weeks "
            "and honestly i learned more about edge cases than i did in any tutorial. "
            "It didn't go as smoothly as i wanted but that's the fun of it i guess. "
            "Thanks for reading this far, and see you next time."
        )

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 900,
        temperature: float = 0.9,
    ) -> str:
        return self.response


# ----- Optional paid backends ----------------------------------------------

class AnthropicBackend(LLMBackend):
    """Claude via the official SDK. Paid."""

    name = "anthropic"

    def __init__(self, model: str = "claude-3-5-sonnet-latest", api_key: Optional[str] = None, profile: Optional[VoiceProfile] = None):
        self.model = model
        self.profile = profile  # accepted for interface compat; unused
        self._anthropic = _try_import("anthropic")
        if api_key:
            import os
            os.environ.setdefault("ANTHROPIC_API_KEY", api_key)

    def health_check(self) -> tuple[bool, str]:
        import os
        if not os.environ.get("ANTHROPIC_API_KEY"):
            return False, "ANTHROPIC_API_KEY not set"
        return True, f"anthropic configured, model={self.model}"

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 900,
        temperature: float = 0.9,
    ) -> str:
        if self._anthropic is None:
            raise RuntimeError("install: pip install anthropic")
        client = self._anthropic.Anthropic()
        msg = client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            temperature=temperature,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        )
        return msg.content[0].text  # type: ignore[index]


class OpenAIBackend(LLMBackend):
    """GPT-4 / GPT-4o via the official SDK."""

    name = "openai"

    def __init__(
        self,
        model: str = "gpt-4o-mini",
        api_key: Optional[str] = None,
        profile: Optional[VoiceProfile] = None,
        base_url: Optional[str] = None,
        api_key_env: str = "OPENAI_API_KEY",
    ):
        """OpenAI backend. Also works for any OpenAI-compatible API (Groq,
        OpenRouter, Together, Mistral) — just pass base_url and the matching
        env var name.
        """
        self.model = model
        self.profile = profile  # accepted for interface compat; unused
        self.base_url = base_url
        self.api_key_env = api_key_env
        self._openai = _try_import("openai")
        if api_key:
            import os
            os.environ.setdefault(api_key_env, api_key)

    def health_check(self) -> tuple[bool, str]:
        import os
        if not os.environ.get(self.api_key_env):
            return False, f"{self.api_key_env} not set"
        provider = self.base_url.split("//")[1].split(".")[0] if self.base_url else "openai"
        return True, f"{provider} configured, model={self.model}"

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 900,
        temperature: float = 0.9,
    ) -> str:
        if self._openai is None:
            raise RuntimeError("install: pip install openai")
        kwargs = {}
        if self.base_url:
            kwargs["base_url"] = self.base_url
        client = self._openai.OpenAI(**kwargs)
        resp = client.chat.completions.create(
            model=self.model,
            temperature=temperature,
            max_tokens=max_tokens,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        )
        return resp.choices[0].message.content or ""


# ----- Preset: Groq (free, fast) -------------------------------------------

class GroqBackend(OpenAIBackend):
    """Groq — fastest inference, generous free tier.

    Get a key: https://console.groq.com/keys
    Set env: GROQ_API_KEY=gsk_...
    """

    name = "groq"

    def __init__(self, model: str = "llama-3.1-8b-instant", api_key: Optional[str] = None, profile=None):
        super().__init__(
            model=model,
            api_key=api_key,
            profile=profile,
            base_url="https://api.groq.com/openai/v1",
            api_key_env="GROQ_API_KEY",
        )


# ----- Preset: OpenRouter (one key, many models) ----------------------------

class OpenRouterBackend(OpenAIBackend):
    """OpenRouter — proxies to many models, some free.

    Get a key: https://openrouter.ai/keys
    Set env: OPENROUTER_API_KEY=sk-or-...
    Free model example: meta-llama/llama-3.1-8b-instruct:free
    """

    name = "openrouter"

    def __init__(self, model: str = "meta-llama/llama-3.1-8b-instruct:free", api_key: Optional[str] = None, profile=None):
        super().__init__(
            model=model,
            api_key=api_key,
            profile=profile,
            base_url="https://openrouter.ai/api/v1",
            api_key_env="OPENROUTER_API_KEY",
        )


# ----- Preset: Together AI ($5 free credits) --------------------------------

class TogetherBackend(OpenAIBackend):
    """Together AI — $5 free credits on signup, then pay-as-you-go.

    Get a key: https://api.together.xyz/settings/api-keys
    Set env: TOGETHER_API_KEY=...
    """

    name = "together"

    def __init__(self, model: str = "meta-llama/Llama-3.1-8B-Instruct-Turbo", api_key: Optional[str] = None, profile=None):
        super().__init__(
            model=model,
            api_key=api_key,
            profile=profile,
            base_url="https://api.together.xyz/v1",
            api_key_env="TOGETHER_API_KEY",
        )


# ----- Preset: Mistral La Plateforme ----------------------------------------

class MistralBackend(OpenAIBackend):
    """Mistral La Plateforme — free tier, OpenAI-compatible.

    Get a key: https://console.mistral.ai/
    Set env: MISTRAL_API_KEY=...
    """

    name = "mistral"

    def __init__(self, model: str = "mistral-small-latest", api_key: Optional[str] = None, profile=None):
        super().__init__(
            model=model,
            api_key=api_key,
            profile=profile,
            base_url="https://api.mistral.ai/v1",
            api_key_env="MISTRAL_API_KEY",
        )


# ----- Preset: Ollama Cloud (hosted Ollama) --------------------------------

class OllamaCloudBackend(OllamaBackend):
    """Ollama Cloud — hosted version of Ollama, same API, no local install.

    Get a key: https://ollama.com/settings/keys (after signin)
    Set env: OLLAMA_API_KEY=...
    Cloud base URL is provided when you create the key.
    """

    name = "ollama-cloud"

    def __init__(
        self,
        model: str = "qwen2.5:7b",
        api_key: Optional[str] = None,
        profile=None,
        base_url: str = "https://ollama.com",
    ):
        # Ollama Cloud uses the same /api/chat endpoint as local Ollama
        # but requires an Authorization header. We set the env var so the
        # parent class can pick it up.
        if api_key:
            import os
            os.environ.setdefault("OLLAMA_API_KEY", api_key)
        self._api_key = api_key or _try_env("OLLAMA_API_KEY", "")
        # Call OllamaBackend.__init__ directly (skipping our setter) so we
        # can set the auth header in generate().
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.profile = profile
        self._requests = _try_import("requests")

    def health_check(self) -> tuple[bool, str]:
        if not self._api_key:
            return False, "OLLAMA_API_KEY not set (get one at ollama.com/settings/keys)"
        return True, f"ollama-cloud configured, model={self.model}"

    def generate(self, system_prompt, user_prompt, *, max_tokens=900, temperature=0.9):
        if self._requests is None:
            raise RuntimeError("install requests: pip install requests")
        r = self._requests.post(
            f"{self.base_url}/api/chat",
            json={
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "stream": False,
                "options": {"temperature": temperature, "num_predict": max_tokens, "repeat_penalty": 1.1},
            },
            headers={"Authorization": f"Bearer {self._api_key}"},
            timeout=180,
        )
        r.raise_for_status()
        return r.json().get("message", {}).get("content", "")


# ----- Preset: Google Gemini (best free tier) ------------------------------

class GeminiBackend(LLMBackend):
    """Google AI Studio / Gemini — best free tier of any provider.

    Get a key: https://aistudio.google.com/apikey
    Set env: GEMINI_API_KEY=...
    Recommended model: gemini-2.0-flash (fast, very capable, free)

    Uses the `google-genai` package (the modern replacement for the deprecated
    `google-generativeai`). Install with: pip install google-genai
    """

    name = "gemini"

    def __init__(self, model: str = "gemini-2.0-flash", api_key: Optional[str] = None, profile=None):
        import os
        self.model = model
        self.profile = profile
        if api_key:
            os.environ.setdefault("GEMINI_API_KEY", api_key)
        self._api_key = os.environ.get("GEMINI_API_KEY")
        # Prefer the new google.genai package; fall back to the old one for
        # compatibility with existing installs.
        self._genai = _try_import("google.genai") or _try_import("google.generativeai")
        self._client = None

    def _ensure_client(self):
        if self._client is not None:
            return
        if not self._api_key:
            raise RuntimeError("GEMINI_API_KEY not set")
        if self._genai is None:
            raise RuntimeError("google-genai not installed — run: pip install google-genai")
        # New package (google.genai)
        if hasattr(self._genai, "Client"):
            self._client = self._genai.Client(api_key=self._api_key)
        else:
            # Old package (google.generativeai) — configure globally
            self._genai.configure(api_key=self._api_key)
            self._client = "legacy"

    def health_check(self) -> tuple[bool, str]:
        import os
        if not os.environ.get("GEMINI_API_KEY"):
            return False, "GEMINI_API_KEY not set (get one free at aistudio.google.com/apikey)"
        if self._genai is None:
            return False, "google-genai not installed (pip install google-genai)"
        return True, f"gemini configured, model={self.model}"

    def generate(self, system_prompt, user_prompt, *, max_tokens=900, temperature=0.9):
        self._ensure_client()
        if self._client == "legacy":
            # Old google.generativeai path
            model = self._genai.GenerativeModel(
                model_name=self.model,
                system_instruction=system_prompt,
                generation_config=self._genai.types.GenerationConfig(
                    temperature=temperature,
                    max_output_tokens=max_tokens,
                ),
            )
            resp = model.generate_content(user_prompt)
            return resp.text or ""
        else:
            # New google.genai path
            resp = self._client.models.generate_content(
                model=self.model,
                contents=user_prompt,
                config=self._genai.types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=temperature,
                    max_output_tokens=max_tokens,
                ),
            )
            return resp.text or ""


def _try_env(name: str, default: str = "") -> str:
    import os
    return os.environ.get(name, default)


# ----- Template backend (fallback only) ------------------------------------

import random  # noqa: E402  (after the other backends for clarity)


class TemplateBackend(LLMBackend):
    """No LLM needed. Used as a fallback if Ollama isn't running.

    The user already noted this feels too collagy. It's here so vault still
    works in a pinch, but the recommended path is Ollama.
    """

    name = "template"

    def __init__(self, profile: Optional[VoiceProfile] = None, seed: Optional[int] = None):
        self.profile = profile
        self.rng = random.Random(seed)

    def health_check(self) -> tuple[bool, str]:
        return True, "template backend (no LLM) — drafts will feel stitched-together"

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 900,
        temperature: float = 0.9,
    ) -> str:
        from vault.templates import TEMPLATES, pick_template

        # user_prompt in template mode is a "TEMPLATE_MODE\n..." string with the
        # project JSON inline. Parse it.
        post_type, project = _parse_template_user_prompt(user_prompt)
        template_name = pick_template(post_type)
        result = TEMPLATES[template_name](project, self.profile, self.rng)
        return result.text


# ----- registry + selector --------------------------------------------------

BACKENDS: dict[str, type[LLMBackend]] = {
    "ollama": OllamaBackend,
    "ollama-cloud": OllamaCloudBackend,
    "template": TemplateBackend,
    "anthropic": AnthropicBackend,
    "openai": OpenAIBackend,
    "groq": GroqBackend,
    "openrouter": OpenRouterBackend,
    "together": TogetherBackend,
    "mistral": MistralBackend,
    "gemini": GeminiBackend,
    "mock": MockBackend,
}


def get_backend(name: str, profile: VoiceProfile, **kwargs) -> LLMBackend:
    if name not in BACKENDS:
        raise ValueError(f"unknown backend: {name}. options: {list(BACKENDS)}")
    return BACKENDS[name](profile=profile, **kwargs)


# ----- prompt building ------------------------------------------------------

# System prompt = the rules. Tightened, with anti-emoji/hashtag/etc spelled
# out so even a 7B model reliably follows them.
VOICE_SYSTEM_PROMPT = """\
You are writing a LinkedIn post in the voice of a specific person (whose
past posts are shown below). The person is a software engineer who is openly
skeptical of LinkedIn. The post is in their voice, NOT a generic LinkedIn post.

HARD RULES — do not violate any of these:
- No emojis anywhere.
- No hashtags, ever.
- No "I'm thrilled/humbled/honored to announce" or similar corporate filler.
- No motivational framing ("This is just the beginning!", "Stay tuned!").
- No "let's connect", no engagement bait, no "drop a 🚀 in the comments".
- No CTA at the end.
- No "Best, Name" or "Sincerely".
- Don't be syrupy. Don't be inspirational. Be a person.
- Lowercase casual style is fine. "I" stays capitalized.
- End casually: "see you next time" or "Thanks for reading this far, and see you next time" or "anyway, see you next time". No "Best, Name".
- Length: 600-1200 chars. If the point is made in 400, that's fine, don't pad.
- Include 1-2 specific technical details. Vague is the enemy.

TONE:
- Direct, sarcastic, warm underneath. Anti-corporate.
- Lead with a strong opinion or honest feeling. No throat-clearing.
- Mix short punchy sentences with longer flowing ones.
- If the post is about LinkedIn itself (meta), mock the genre by name.
- Subvert expectations occasionally: set up an emotional beat, then pull the rug.
  Example pattern: "My father died.... No its not the case. Sorry guys no sad story this time."

OUTPUT FORMAT:
- Output ONLY the post text. No preamble, no "Here's a draft:", no
  "Let me know if...", no explanation, no markdown formatting. Just the post.
"""


def build_user_prompt(
    post_type: str,
    project,
    voice_samples: list[str],
    profile: VoiceProfile,
) -> str:
    """Build the user prompt for an LLM call.

    Strategy: include 2-3 actual voice samples in the prompt so the LLM can
    mimic the style directly, not just follow a description. This is what
    makes a 7B model usable for voice cloning.
    """
    # Pick the 2-3 best samples (most recent, longest, varied)
    samples = list(voice_samples)
    if not samples:
        samples_text = (
            "(no voice samples yet — run `vault voice add \"...\"` to add some)"
        )
    else:
        # truncate each sample so the prompt doesn't explode the context
        truncated = [s[:1200] + ("…" if len(s) > 1200 else "") for s in samples[-3:]]
        samples_text = "\n\n---\n\n".join(truncated)

    type_descriptions = {
        "project_milestone": (
            "An update on an in-progress project. Open with the usual greeting, "
            "set up what it is, mention what went wrong (always something), "
            "what you learned, and sign off casually. Be specific about the tech."
        ),
        "quick_win": (
            "A short post about something small you shipped recently. "
            "Keep it tight, under 400 chars, casual."
        ),
        "anti_linkedin_rant": (
            "A genre-satire post about LinkedIn itself. Lead with the strong "
            "opinion, name the tropes, concede the practical reality, then "
            "pivot to what you're actually doing here. This is the user's "
            "signature genre and they do it well."
        ),
        "learning_moment": (
            "Reflective post about a specific thing you learned the hard way. "
            "Open with the topic, the failure, the lesson, sign off."
        ),
    }
    type_desc = type_descriptions.get(post_type, type_descriptions["project_milestone"])

    tags_str = ", ".join(project.tags) if project.tags else "(no tags)"
    progress_str = f"{project.progress}%" if project.status == "active" else "n/a"

    return f"""\
Here are 2-3 of the user's past LinkedIn posts. Study them carefully. Match:
their sentence rhythm (short punchy + long flowing), their vocabulary
(sarcastic, anti-corporate, swears a little, lowercase casual), their
recurring motifs ("hey guys", "see you next time", "still hate linkedin"),
their habit of mocking the genre, their willingness to subvert expectations.

=== USER'S VOICE SAMPLES ===

{samples_text}

=== TASK ===

Write a LinkedIn post in their voice about this project:

Title: {project.title}
What it is: {project.description or '(no description yet — write a generic one that fits)'}
Tags: {tags_str}
Size: {project.size or 'unsized'} (weekend / month / long_haul)
Progress: {progress_str}

Post type: {post_type}
{type_desc}

Output ONLY the post. No preamble, no explanation, no markdown.
"""


# Legacy name kept for backwards compat — the post_generator now calls
# build_user_prompt directly. build_template_user_prompt is used only by the
# TemplateBackend which builds a minimal prompt and parses it back.
def build_template_user_prompt(post_type: str, project) -> str:
    """Minimal prompt for the template backend. Parsed back into a Project."""
    import json
    return (
        "TEMPLATE_MODE\n"
        f"post_type: {post_type}\n"
        "project_json:\n"
        + json.dumps(
            {
                "id": getattr(project, "id", 0),
                "title": project.title,
                "description": project.description,
                "tags": project.tags,
                "size": project.size,
                "progress": project.progress,
                "status": project.status,
            },
            indent=2,
        )
    )


def _parse_template_user_prompt(prompt: str):
    """Inverse of build_template_user_prompt — used by TemplateBackend only."""
    import json
    from dataclasses import dataclass as _dc
    from typing import List as _List

    if not prompt.startswith("TEMPLATE_MODE"):
        raise ValueError("not a template-mode prompt")
    rest = prompt[len("TEMPLATE_MODE\n") :]
    lines = rest.split("\n", 1)
    post_type = lines[0].replace("post_type:", "").strip()
    body = lines[1] if len(lines) > 1 else ""
    body = body.replace("project_json:", "", 1).strip()
    data = json.loads(body)

    @_dc
    class _P:
        id: int = 0
        title: str = ""
        description: str = ""
        tags: _List[str] = None  # type: ignore[assignment]
        size: Optional[str] = None
        progress: int = 0
        status: str = ""

        def __post_init__(self):
            if self.tags is None:
                self.tags = []

    p = _P(
        id=data.get("id", 0),
        title=data.get("title", ""),
        description=data.get("description", ""),
        tags=data.get("tags", []),
        size=data.get("size"),
        progress=data.get("progress", 0),
        status=data.get("status", ""),
    )
    return post_type, p


# ----- response cleaning ----------------------------------------------------

# Patterns the LLM might add that we want stripped. Defense in depth — the
# post_generator also runs sanitize() which catches emojis/hashtags/etc.
_LEADING_META = re.compile(
    r"^\s*("
    r"here('?| i)s[^.\n]*?(draft|post|version|attempt)[^.\n]*?[:,]\s*|"
    r"certainly[,!.]?\s*|sure[,!.]?\s*|of course[,!.]?\s*|"
    r"draft:\s*|post:\s*|here you go[,!.:]?\s*|here is[^.\n]*?[:,]\s*"
    r")",
    re.I,
)
_TRAILING_META = re.compile(
    r"\s*(let me know if.*|hope this helps.*|feel free to.*|"
    r"want me to (try|adjust|rewrite).*)$",
    re.I,
)
_MARKDOWN = re.compile(r"\*\*+|__+|`+|^#{1,6}\s+|^\s*[-*]\s+", re.M)


def clean_llm_response(text: str) -> str:
    """Strip the meta-noise LLMs add around the actual post."""
    if not text:
        return ""
    out = text.strip()

    # If response has multiple paragraphs separated by ---, take the longest
    # non-empty block (sometimes models output "post 1:\n...\n---\npost 2:\n...")
    if "---" in out:
        blocks = [b.strip() for b in out.split("---") if b.strip()]
        if blocks:
            out = max(blocks, key=len)

    # If the response is "meta-line:\n\nactual post...", drop the meta prefix
    if "\n\n" in out:
        first_block, rest = out.split("\n\n", 1)
        if (first_block.rstrip().endswith(":") or len(first_block) < 80) and len(rest) > 200:
            out = rest.strip()

    # strip "Here's a draft in your voice:" type lead-ins
    out = _LEADING_META.sub("", out, count=1)

    # strip trailing "let me know if..." type meta
    out = _TRAILING_META.sub("", out)

    # strip markdown
    out = _MARKDOWN.sub("", out)

    # strip any quote-wrapping
    out = out.strip().strip('"').strip("'").strip()

    return out.strip()
