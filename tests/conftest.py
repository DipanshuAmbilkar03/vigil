from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from vigil.agent.service import ComplianceAgent
from vigil.config import Settings
from vigil.embeddings import HashEmbedder
from vigil.llm.fake import FakeLLM
from vigil.rag.ingest import ingest_files
from vigil.rag.rerank import LexicalReranker
from vigil.rag.retriever import HybridRetriever
from vigil.rag.store import MemoryVectorStore

POLICY_DIR = Path(__file__).resolve().parents[1] / "data" / "policies"
SAMPLE_FRAME = Path(__file__).resolve().parents[1] / "data" / "samples" / "north-03-hazard.json"


def image_bytes(
    size: tuple[int, int] = (640, 480),
    *,
    fmt: str = "JPEG",
    mode: str = "RGB",
    color: tuple[int, ...] = (120, 140, 160),
    exif: Image.Exif | None = None,
) -> bytes:
    """Build a small valid image in memory for upload tests."""
    image = Image.new(mode, size, color)
    buffer = io.BytesIO()
    kwargs = {"format": fmt}
    if exif is not None:
        kwargs["exif"] = exif
    image.save(buffer, **kwargs)
    return buffer.getvalue()


@pytest.fixture
def jpeg_bytes() -> bytes:
    return image_bytes()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # Hermetic: never inherit the developer's real .env (e.g. a locally set
    # VIGIL_ADMIN_PASSWORD would change auth behavior for every test).
    return Settings(
        _env_file=None,
        env="test",
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        vector_backend="memory",
        memory_store_path=tmp_path / "vectors.json",
        embedding_backend="hash",
        embedding_dim=384,
        llm_backend="fake",
        retrieve_k=8,
        final_k=8,
        reranker="lexical",
        confidence_threshold=0.6,
    )


@pytest.fixture
def embedder(settings: Settings) -> HashEmbedder:
    return HashEmbedder(dim=settings.embedding_dim)


@pytest.fixture
def store() -> MemoryVectorStore:
    return MemoryVectorStore(path=None)


@pytest.fixture
def seeded_store(store: MemoryVectorStore, embedder: HashEmbedder) -> MemoryVectorStore:
    ingest_files([POLICY_DIR], store, embedder)
    return store


@pytest.fixture
def retriever(seeded_store: MemoryVectorStore, embedder: HashEmbedder) -> HybridRetriever:
    return HybridRetriever(
        seeded_store,
        embedder,
        retrieve_k=8,
        final_k=8,
        reranker=LexicalReranker(),
    )


@pytest.fixture
def agent(retriever: HybridRetriever, settings: Settings) -> ComplianceAgent:
    return ComplianceAgent(retriever, FakeLLM(), settings, engine="pipeline")


class ScriptedLLM:
    """Returns queued responses in order; repeats the last one."""

    model = "scripted"

    def __init__(self, payloads: list[dict]) -> None:
        self._payloads = payloads
        self.calls: list[str] = []

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        json_schema=None,
        temperature=0.0,
        max_tokens=1200,
        image_data_url=None,
    ) -> str:
        import json

        self.calls.append(prompt)
        index = min(len(self.calls) - 1, len(self._payloads) - 1)
        return json.dumps(self._payloads[index])


@pytest.fixture
def scripted() -> type[ScriptedLLM]:
    return ScriptedLLM
