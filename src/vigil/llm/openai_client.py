from __future__ import annotations

from typing import Any

from tenacity import retry, stop_after_attempt, wait_exponential

from vigil.llm.base import LLMError


class OpenAIClient:
    """Chat Completions wrapper with native structured outputs."""

    def __init__(
        self,
        model: str,
        api_key: str,
        timeout: float = 60.0,
        base_url: str | None = None,
    ) -> None:
        from openai import OpenAI

        self.model = model
        client_kwargs: dict[str, Any] = {
            "api_key": api_key,
            "timeout": timeout,
            "max_retries": 0,
        }
        if base_url:
            client_kwargs["base_url"] = base_url
        self._client = OpenAI(**client_kwargs)

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=8), reraise=True)
    def complete(
        self,
        *,
        system: str,
        prompt: str,
        json_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1200,
        image_data_url: str | None = None,
    ) -> str:
        user_content: Any = prompt
        if image_data_url:
            user_content = [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": image_data_url}},
            ]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ]
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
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
            # Reasoning models can spend the whole budget thinking and return
            # an empty completion with finish_reason="length". Retry once
            # with a larger budget instead of failing the whole answer.
            if (
                not (response.choices[0].message.content or "")
                and response.choices[0].finish_reason == "length"
                and max_tokens < 16000
            ):
                kwargs["max_tokens"] = min(max_tokens * 2, 16000)
                response = self._client.chat.completions.create(**kwargs)
        except Exception as exc:  # provider errors are not all the same type
            raise LLMError(f"openai completion failed: {exc}") from exc
        choice = response.choices[0]
        content = choice.message.content
        if not content:
            raise LLMError(
                f"openai returned an empty completion (finish_reason={choice.finish_reason})"
            )
        return content
