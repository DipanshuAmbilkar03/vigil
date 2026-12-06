"""The public entry point into the reasoning system."""

from __future__ import annotations

from typing import Any, Literal

from vigil.agent.graph import LANGGRAPH_AVAILABLE, build_graph, run_graph
from vigil.agent.nodes import AgentDeps
from vigil.agent.pipeline import run_pipeline
from vigil.config import Settings, get_settings
from vigil.embeddings import build_embedder
from vigil.llm import LLMClient, build_llm
from vigil.rag.rerank import build_reranker
from vigil.rag.retriever import HybridRetriever
from vigil.rag.store import build_store
from vigil.schemas import FrameObservations, IncidentReport, SafetyEvent
from vigil.vision.events import generate_events

Engine = Literal["auto", "graph", "pipeline"]


class ComplianceAgent:
    def __init__(
        self,
        retriever: HybridRetriever,
        llm: LLMClient,
        settings: Settings | None = None,
        *,
        engine: Engine = "auto",
    ) -> None:
        self.settings = settings or get_settings()
        self.deps = AgentDeps(retriever=retriever, llm=llm, settings=self.settings)
        self.engine = self._select_engine(engine)
        self._graph = build_graph(self.deps) if self.engine == "graph" else None

    def _select_engine(self, engine: Engine) -> Literal["graph", "pipeline"]:
        if engine == "auto":
            return "graph" if LANGGRAPH_AVAILABLE else "pipeline"
        if engine == "graph" and not LANGGRAPH_AVAILABLE:
            raise RuntimeError("langgraph is not installed; use engine='pipeline'")
        return engine

    def analyze(self, event: SafetyEvent) -> IncidentReport:
        if self.engine == "graph":
            return run_graph(event, self.deps, self._graph)
        return run_pipeline(event, self.deps)

    def analyze_frame(self, observations: FrameObservations) -> list[IncidentReport]:
        events = generate_events(
            observations,
            ppe_iou_threshold=self.settings.ppe_iou_threshold,
        )
        return [self.analyze(event) for event in events]


def build_agent(
    settings: Settings | None = None,
    *,
    engine: Engine = "auto",
    llm: LLMClient | None = None,
    store: Any | None = None,
) -> ComplianceAgent:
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
    return ComplianceAgent(
        retriever=retriever,
        llm=llm or build_llm(settings),
        settings=settings,
        engine=engine,
    )
