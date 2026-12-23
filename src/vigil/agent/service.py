"""The public entry point into the reasoning system."""

from __future__ import annotations

import logging
from typing import Any, Literal

from vigil.agent.graph import LANGGRAPH_AVAILABLE, build_graph, run_graph
from vigil.agent.nodes import AgentDeps, build_rule_checks, clamp_severity, event_summary
from vigil.agent.pipeline import run_pipeline
from vigil.config import Settings, get_settings
from vigil.embeddings import build_embedder
from vigil.llm import LLMClient, build_llm
from vigil.rag.rerank import build_reranker
from vigil.rag.retriever import HybridRetriever
from vigil.rag.store import build_store
from vigil.schemas import (
    SEVERITY_HINTS,
    FrameObservations,
    IncidentReport,
    SafetyEvent,
    Severity,
)
from vigil.vision.events import generate_events

Engine = Literal["auto", "graph", "pipeline"]
logger = logging.getLogger(__name__)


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
        started = self.deps.clock()
        try:
            if self.engine == "graph":
                return run_graph(event, self.deps, self._graph)
            return run_pipeline(event, self.deps)
        except Exception as exc:
            # A provider outage or malformed response must not fail the whole
            # frame or invent an assessment. Degrade to a deterministic review
            # item that preserves the hazard and the severity floor.
            elapsed_ms = max(0, int((self.deps.clock() - started) * 1000))
            return self._unavailable_report(event, exc, elapsed_ms)

    def _unavailable_report(
        self, event: SafetyEvent, exc: Exception, elapsed_ms: int
    ) -> IncidentReport:
        error_type = type(exc).__name__
        detail = " ".join(str(exc).split())[:200]
        logger.warning(
            "assessment unavailable for event %s (%s): %s: %s",
            event.event_id,
            event.hazard.value,
            error_type,
            detail,
        )
        severity = clamp_severity(event.hazard, Severity(SEVERITY_HINTS[event.hazard]))
        return IncidentReport(
            event_id=event.event_id,
            hazard=event.hazard,
            hazard_label=event.hazard_label,
            severity=severity,
            summary=event_summary(event),
            rationale=(
                "Automated policy assessment is unavailable because the LLM provider "
                "failed or returned an invalid response. No policy citation is asserted; "
                "this finding is routed to a human reviewer."
            ),
            required_actions=[
                "Review this finding manually against the site safety policy before acting.",
                "Retry the automated assessment when the LLM provider is available.",
            ],
            citations=[],
            camera_id=event.camera_id,
            frame_ref=event.frame_ref,
            captured_at=event.captured_at,
            model=self.deps.llm.model,
            confidence=0.0,
            grounded=False,
            needs_human_review=True,
            attempts=0,
            latency_ms=elapsed_ms,
            rule_checks=build_rule_checks(
                event,
                citations=[],
                invalid=[],
                grounded=False,
                confidence=0.0,
                proposed_severity=None,
                final_severity=severity,
                needs_human_review=True,
                confidence_threshold=self.settings.confidence_threshold,
            ),
            trace={
                "steps": [
                    {
                        "step": "unavailable",
                        "t_ms": float(elapsed_ms),
                        "error_type": error_type,
                    }
                ],
                "error": {"type": error_type, "message": detail},
            },
        )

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
