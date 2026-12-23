"""Dependency wiring for the API.

One explicit composition root. Everything the routes need is constructed here,
so tests can substitute any part without touching route code.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from vigil.agent.service import ComplianceAgent, build_agent
from vigil.chat import ChatService
from vigil.config import Settings, get_settings
from vigil.db import Repository, init_db, make_engine
from vigil.embeddings import Embedder, build_embedder
from vigil.llm import LLMClient, build_llm
from vigil.rag.rerank import build_reranker
from vigil.rag.retriever import HybridRetriever
from vigil.rag.store import VectorStore, build_store


@dataclass
class Services:
    settings: Settings
    store: VectorStore
    embedder: Embedder
    retriever: HybridRetriever
    agent: ComplianceAgent
    chat: ChatService
    repo: Repository
    detector: Any | None = field(default=None, init=False, repr=False)
    detector_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def get_detector(self) -> Any:
        """Load the vision model once per process, lazily."""
        if self.detector is None:
            with self.detector_lock:
                if self.detector is None:
                    from vigil.vision.detector import build_detector

                    self.detector = build_detector(self.settings)
        return self.detector


def build_services(
    settings: Settings | None = None,
    *,
    llm: LLMClient | None = None,
    store: VectorStore | None = None,
) -> Services:
    settings = settings or get_settings()
    store = store or build_store(settings)
    embedder = build_embedder(settings)
    retriever = HybridRetriever(
        store,
        embedder,
        retrieve_k=settings.retrieve_k,
        final_k=settings.retrieve_k,
        rrf_k=settings.rrf_k,
        reranker=build_reranker(settings.reranker),
    )
    llm_client = llm or build_llm(settings)
    agent = ComplianceAgent(
        retriever=retriever,
        llm=llm_client,
        settings=settings,
    )
    chat = ChatService(retriever=retriever, llm=llm_client, settings=settings)
    engine = make_engine(settings)
    init_db(engine)
    return Services(
        settings=settings,
        store=store,
        embedder=embedder,
        retriever=retriever,
        agent=agent,
        chat=chat,
        repo=Repository(engine),
    )


__all__ = ["Services", "build_agent", "build_services"]
