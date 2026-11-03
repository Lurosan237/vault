"""Backend catalog — pure data, no external deps. Used by the wizard + tests.

Each entry is a dict with:
- name: the backend identifier (matches llm_backend.py BACKENDS)
- label: display name
- description: what it is, when to use it
- needs_key_env: env var name to set the API key, or None for no key
- get_key_url: where to get a key, or None
- no_local_storage: True if it's an online service
"""

from __future__ import annotations

BACKEND_PROFILES: list[dict] = [
    {
        "name": "gemini",
        "label": "Gemini (recommended)",
        "description": "Google's Gemini 2.0 Flash. Best free tier of any provider (1500 requests/day). No install, no storage.",
        "needs_key_env": "GEMINI_API_KEY",
        "get_key_url": "https://aistudio.google.com/apikey",
        "no_local_storage": True,
    },
    {
        "name": "groq",
        "label": "Groq",
        "description": "Fastest inference, ~30 req/min free. Uses Llama or Qwen under the hood.",
        "needs_key_env": "GROQ_API_KEY",
        "get_key_url": "https://console.groq.com/keys",
        "no_local_storage": True,
    },
    {
        "name": "openrouter",
        "label": "OpenRouter",
        "description": "Many free models via one key. 'meta-llama/llama-3.1-8b-instruct:free' is a solid pick.",
        "needs_key_env": "OPENROUTER_API_KEY",
        "get_key_url": "https://openrouter.ai/keys",
        "no_local_storage": True,
    },
    {
        "name": "ollama-cloud",
        "label": "Ollama Cloud",
        "description": "Hosted Ollama. Same API as local Ollama, no install. Free credits on signup, then pay.",
        "needs_key_env": "OLLAMA_API_KEY",
        "get_key_url": "https://ollama.com/settings/keys",
        "no_local_storage": True,
    },
    {
        "name": "ollama",
        "label": "Ollama (local)",
        "description": "Local LLM. Free, private, but needs ~5GB of disk per model. Use if you have storage.",
        "needs_key_env": None,
        "get_key_url": None,
        "no_local_storage": False,
    },
    {
        "name": "together",
        "label": "Together AI",
        "description": "$5 free credits on signup. OpenAI-compatible. Cheap after that.",
        "needs_key_env": "TOGETHER_API_KEY",
        "get_key_url": "https://api.together.xyz/settings/api-keys",
        "no_local_storage": True,
    },
    {
        "name": "mistral",
        "label": "Mistral La Plateforme",
        "description": "Free tier, EU data residency. OpenAI-compatible.",
        "needs_key_env": "MISTRAL_API_KEY",
        "get_key_url": "https://console.mistral.ai/",
        "no_local_storage": True,
    },
    {
        "name": "anthropic",
        "label": "Anthropic (paid)",
        "description": "Claude. Best at voice mimicry, but paid.",
        "needs_key_env": "ANTHROPIC_API_KEY",
        "get_key_url": "https://console.anthropic.com/settings/keys",
        "no_local_storage": True,
    },
    {
        "name": "openai",
        "label": "OpenAI (paid)",
        "description": "GPT-4o / GPT-4o-mini. Reliable, paid.",
        "needs_key_env": "OPENAI_API_KEY",
        "get_key_url": "https://platform.openai.com/api-keys",
        "no_local_storage": True,
    },
    {
        "name": "template",
        "label": "Template (no LLM, fallback only)",
        "description": "No API needed. Drafts feel collagy. Use as fallback if you don't have an API key yet.",
        "needs_key_env": None,
        "get_key_url": None,
        "no_local_storage": True,
    },
]
