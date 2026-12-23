from __future__ import annotations

from typing import Literal

from vigil.config import Settings, get_settings
from vigil.llm.base import LLMClient, LLMError
from vigil.llm.fake import FakeLLM, parse_json_object

Tier = Literal["reasoning", "fast"]


def build_llm(settings: Settings | None = None, tier: Tier = "reasoning") -> LLMClient:
    """Construct the configured provider, failing loudly on missing credentials."""
    settings = settings or get_settings()
    model = settings.reasoning_model if tier == "reasoning" else settings.fast_model

    if settings.llm_backend == "fake":
        return FakeLLM()

    if settings.llm_backend == "openai":
        if settings.openai_api_key is None:
            raise LLMError("VIGIL_OPENAI_API_KEY is required when VIGIL_LLM_BACKEND=openai")
        from vigil.llm.openai_client import OpenAIClient

        return OpenAIClient(
            model=model,
            api_key=settings.openai_api_key.get_secret_value(),
            timeout=settings.llm_timeout_seconds,
            base_url=settings.openai_base_url,
        )

    if settings.llm_backend == "anthropic":
        if settings.anthropic_api_key is None:
            raise LLMError("VIGIL_ANTHROPIC_API_KEY is required when VIGIL_LLM_BACKEND=anthropic")
        from vigil.llm.anthropic_client import AnthropicClient

        return AnthropicClient(
            model=model,
            api_key=settings.anthropic_api_key.get_secret_value(),
            timeout=settings.llm_timeout_seconds,
            base_url=settings.anthropic_base_url,
        )

    raise LLMError(f"unknown llm backend: {settings.llm_backend}")


__all__ = ["FakeLLM", "LLMClient", "LLMError", "build_llm", "parse_json_object"]
