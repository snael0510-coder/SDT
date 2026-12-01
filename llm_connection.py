"""Provider configuration shared by both Streamlit apps.

OpenRouter SDK instructions:
https://openrouter.ai/docs/guides/community/openai-sdk
"""

from __future__ import annotations

import os
from collections.abc import Callable

from openai import OpenAI

PROVIDER_LABELS = {"openai": "OpenAI", "openrouter": "OpenRouter"}
BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}
DEFAULT_MODELS = {
    "openai": "gpt-6-luna",
    "openrouter": "openai/gpt-6-luna",
}
KEY_SETTINGS = {"openai": "OPENAI_API_KEY", "openrouter": "OPENROUTER_API_KEY"}


def normalize_provider(value: str) -> str:
    provider = value.strip().lower()
    if provider not in PROVIDER_LABELS:
        raise ValueError("LLM_PROVIDER must be openai or openrouter")
    return provider


def configured_provider(get_value: Callable[[str], str] = os.getenv) -> str:
    explicit = get_value("LLM_PROVIDER") or ""
    if explicit.strip():
        return normalize_provider(explicit)
    if get_value("OPENROUTER_API_KEY") and not get_value("OPENAI_API_KEY"):
        return "openrouter"
    return "openai"


def normalize_model(provider: str, model: str) -> str:
    provider = normalize_provider(provider)
    model = model.strip()
    # Accept the requested default in either service's spelling.
    if provider == "openrouter" and model == "gpt-6-luna":
        return DEFAULT_MODELS[provider]
    if provider == "openai" and model == "openai/gpt-6-luna":
        return DEFAULT_MODELS[provider]
    return model


def configured_model(provider: str, get_value: Callable[[str], str] = os.getenv) -> str:
    provider = normalize_provider(provider)
    specific = (get_value(f"{provider.upper()}_MODEL") or "").strip()
    legacy = (get_value("RESEARCH_MODEL") or "").strip()
    return normalize_model(provider, specific or legacy or DEFAULT_MODELS[provider])


def create_llm_client(provider: str, api_key: str, timeout: float = 60.0) -> OpenAI:
    provider = normalize_provider(provider)
    if not api_key.strip():
        raise ValueError("API key is required for the selected service")
    # Explicit endpoints prevent an unrelated OPENAI_BASE_URL environment
    # setting from routing a key to a different service.
    return OpenAI(
        api_key=api_key.strip(),
        base_url=BASE_URLS[provider],
        timeout=timeout,
        max_retries=0,
    )
