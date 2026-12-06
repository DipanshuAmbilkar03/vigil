from __future__ import annotations

from typing import Any

from tenacity import retry, stop_after_attempt, wait_exponential

from vigil.llm.base import LLMError


class OpenAIClient:
    """Chat Completions wrapper with native structured outputs."""

    def __init__(self, model: str, api_key: str, timeout: float = 60.0) -> None:
        from openai import OpenAI

        self.model = model
        self._client = OpenAI(api_key=api_key, timeout=timeout, max_retries=0)

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=8), reraise=True)
    def complete(
        self,
        *,
        system: str,
        prompt: str,
        json_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1200,
    ) -> str:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_schema is not None:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "response", "strict": True, "schema": json_schema},
            }
        try:
            response = self._client.chat.completions.create(**kwargs)
        except Exception as exc:  # provider errors are not all the same type
            raise LLMError(f"openai completion failed: {exc}") from exc
        content = response.choices[0].message.content
        if not content:
            raise LLMError("openai returned an empty completion")
        return content
