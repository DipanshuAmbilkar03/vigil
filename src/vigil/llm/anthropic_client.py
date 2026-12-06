from __future__ import annotations

from typing import Any

from tenacity import retry, stop_after_attempt, wait_exponential

from vigil.llm.base import LLMError


class AnthropicClient:
    """Messages API wrapper. Structured output is requested via the prompt."""

    def __init__(self, model: str, api_key: str, timeout: float = 60.0) -> None:
        from anthropic import Anthropic

        self.model = model
        self._client = Anthropic(api_key=api_key, timeout=timeout, max_retries=0)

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
        # Note: current Anthropic SDK builds no longer accept `temperature` on
        # messages.create; determinism is requested via the system prompt.
        system_prompt = system
        if json_schema is not None:
            system_prompt = (
                f"{system}\n\nRespond with a single JSON object matching this schema. "
                f"No prose, no markdown fences.\n{json_schema}"
            )
        try:
            response = self._client.messages.create(
                model=self.model,
                system=system_prompt,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=max_tokens,
            )
        except Exception as exc:
            raise LLMError(f"anthropic completion failed: {exc}") from exc
        text = "".join(block.text for block in response.content if block.type == "text")
        if not text:
            raise LLMError("anthropic returned an empty completion")
        return text
