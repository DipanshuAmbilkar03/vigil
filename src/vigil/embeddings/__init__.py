from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from itertools import pairwise
from typing import Protocol, runtime_checkable

import numpy as np

_TOKEN_RE = re.compile(r"[a-z0-9]+")


@runtime_checkable
class Embedder(Protocol):
    name: str
    dim: int

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        """Return an (n, dim) float32 matrix, each row L2-normalised."""
        ...


class HashEmbedder:
    """Deterministic signed-hashing embedding.

    No API key, no model download, stable across processes and machines.
    Quality is roughly "bag of words with collisions", which is exactly enough
    to make the retrieval tests meaningful while the real embedder is a config
    flag away. Never use this in production — `VIGIL_EMBEDDING_BACKEND=openai`.
    """

    name = "hash"

    def __init__(self, dim: int = 384) -> None:
        if dim < 8:
            raise ValueError("embedding dim must be >= 8")
        self.dim = dim

    def _bucket(self, token: str) -> tuple[int, float]:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        return value % self.dim, 1.0 if (value >> 63) & 1 else -1.0

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        matrix = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            tokens = _TOKEN_RE.findall(text.lower())
            for token in tokens:
                idx, sign = self._bucket(token)
                matrix[row, idx] += sign
            # Bigrams give a little phrase sensitivity for clause numbers.
            for left, right in pairwise(tokens):
                idx, sign = self._bucket(f"{left}_{right}")
                matrix[row, idx] += 0.5 * sign
            norm = np.linalg.norm(matrix[row])
            if norm > 0:
                matrix[row] /= norm
        return matrix


class OpenAIEmbedder:
    name = "openai"

    def __init__(self, model: str, api_key: str, dim: int, batch_size: int = 96) -> None:
        from openai import OpenAI

        self.model = model
        self.dim = dim
        self._batch_size = batch_size
        self._client = OpenAI(api_key=api_key, max_retries=3)

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        rows: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            response = self._client.embeddings.create(model=self.model, input=batch)
            rows.extend(item.embedding for item in response.data)
        matrix = np.asarray(rows, dtype=np.float32)
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return matrix / norms


def build_embedder(settings=None) -> Embedder:
    from vigil.config import get_settings

    settings = settings or get_settings()
    if settings.embedding_backend == "hash":
        return HashEmbedder(dim=settings.embedding_dim)
    if settings.embedding_backend == "openai":
        if settings.openai_api_key is None:
            raise RuntimeError("VIGIL_OPENAI_API_KEY required for the openai embedder")
        return OpenAIEmbedder(
            model=settings.embedding_model,
            api_key=settings.openai_api_key.get_secret_value(),
            dim=settings.embedding_dim,
        )
    raise RuntimeError(f"unknown embedding backend: {settings.embedding_backend}")


__all__ = ["Embedder", "HashEmbedder", "OpenAIEmbedder", "build_embedder"]
