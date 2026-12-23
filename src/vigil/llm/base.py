"""Provider-agnostic LLM interface.

The agent only ever sees `LLMClient`. That keeps the graph testable without
network calls and makes swapping providers a config change.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


class LLMError(RuntimeError):
    """Raised when a provider cannot fulfil a completion."""


@runtime_checkable
class LLMClient(Protocol):
    model: str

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
        """Return the raw text of the completion.

        Providers that support vision receive `image_data_url` (a base64 JPEG,
        PNG, or WebP data URL) alongside the text prompt. Text-only providers
        may ignore it.
        """
        ...
