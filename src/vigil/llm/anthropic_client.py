from __future__ import annotations

from typing import Any

from tenacity import retry, stop_after_attempt, wait_exponential

from vigil.llm.base import LLMError


class AnthropicClient:
    """Messages API wrapper. Structured output is requested via the prompt."""

    def __init__(
        self,
        model: str,
        api_key: str,
        timeout: float = 60.0,
        base_url: str | None = None,
    ) -> None:
        from anthropic import Anthropic

        self.model = model
        client_kwargs: dict[str, Any] = {"api_key": api_key, "timeout": timeout, "max_retries": 0}
        if base_url:
            client_kwargs["base_url"] = base_url
        self._client = Anthropic(**client_kwargs)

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
        # Note: current Anthropic SDK builds no longer accept `temperature` on
        # messages.create; determinism is requested via the system prompt.
        system_prompt = system
        if json_schema is not None:
            system_prompt = (
                f"{system}\n\nRespond with a single JSON object matching this schema. "
                f"No prose, no markdown fences.\n{json_schema}"
            )
        user_content: Any = prompt
        if image_data_url:
            header, _, data = image_data_url.partition(",")
            if header.startswith("data:") and ";base64" in header and data:
                media_type = header[len("data:") :].split(";", 1)[0]
                user_content = [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": data,
                        },
                    },
                    {"type": "text", "text": prompt},
                ]
        try:
            response = self._client.messages.create(
                model=self.model,
                system=system_prompt,
                messages=[{"role": "user", "content": user_content}],
                max_tokens=max_tokens,
            )
        except Exception as exc:
            raise LLMError(f"anthropic completion failed: {exc}") from exc
        text = "".join(block.text for block in response.content if block.type == "text")
        if not text:
            raise LLMError("anthropic returned an empty completion")
        return text
