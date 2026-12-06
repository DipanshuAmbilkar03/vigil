"""Agent nodes.

Pure-ish functions over `AgentState`: they read the state, call a dependency,
and return a partial update. No framework imports here, which is what lets the
same nodes run inside LangGraph *and* in the dependency-free sequential
pipeline used by tests.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypedDict

from vigil.agent.prompts import ASSESSMENT_SCHEMA, SYSTEM_PROMPT, build_assess_prompt
from vigil.agent.tools import build_query, verify_grounding
from vigil.config import Settings
from vigil.llm import LLMClient, parse_json_object
from vigil.rag.retriever import HybridRetriever
from vigil.schemas import (
    SEVERITY_HINTS,
    Assessment,
    Citation,
    HazardType,
    IncidentReport,
    RetrievedChunk,
    SafetyEvent,
    Severity,
)

#: Hazards that can never be assessed below `high` — a deterministic guardrail
#: that does not depend on the model behaving.
SEVERITY_FLOOR: dict[HazardType, Severity] = {
    HazardType.UNAUTHORIZED_ZONE: Severity.HIGH,
    HazardType.PEDESTRIAN_VEHICLE_PROXIMITY: Severity.HIGH,
}
SEVERITY_ORDER = [Severity.LOW, Severity.MEDIUM, Severity.HIGH, Severity.CRITICAL]


class AgentState(TypedDict, total=False):
    event: SafetyEvent
    query: str
    candidates: list[RetrievedChunk]
    assessment: Assessment
    invalid: list[str]
    issues: list[str]
    attempts: int
    started_at: float
    trace: list[dict[str, Any]]
    report: IncidentReport


@dataclass
class AgentDeps:
    retriever: HybridRetriever
    llm: LLMClient
    settings: Settings
    clock: Callable[[], float] = time.perf_counter


def _step(state: AgentState, **payload: Any) -> list[dict[str, Any]]:
    trace = list(state.get("trace", []))
    trace.append(
        {"step": payload.pop("step"), "t_ms": round(payload.pop("t_ms", 0.0), 2), **payload}
    )
    return trace


# --------------------------------------------------------------------------- #
# nodes
# --------------------------------------------------------------------------- #
def retrieve(state: AgentState, deps: AgentDeps) -> dict[str, Any]:
    started = deps.clock()
    event = state["event"]
    query = build_query(event)
    candidates = deps.retriever.search(query, k=deps.settings.retrieve_k)
    return {
        "query": query,
        "candidates": candidates,
        "trace": _step(
            state,
            step="retrieve",
            t_ms=(deps.clock() - started) * 1000,
            query=query,
            candidates=len(candidates),
        ),
    }


def assess(state: AgentState, deps: AgentDeps) -> dict[str, Any]:
    started = deps.clock()
    event = state["event"]
    candidates = state.get("candidates", [])
    prompt = build_assess_prompt(event, candidates, invalid_citations=state.get("invalid"))

    raw = deps.llm.complete(system=SYSTEM_PROMPT, prompt=prompt, json_schema=ASSESSMENT_SCHEMA)
    payload = parse_json_object(raw)
    assessment = _to_assessment(payload, event, candidates)
    attempts = state.get("attempts", 0) + 1
    return {
        "assessment": assessment,
        "attempts": attempts,
        "trace": _step(
            state,
            step="assess",
            t_ms=(deps.clock() - started) * 1000,
            attempt=attempts,
            model=deps.llm.model,
            citations=len(assessment.citations),
            repair=bool(state.get("invalid")),
        ),
    }


def verify(state: AgentState, deps: AgentDeps) -> dict[str, Any]:
    started = deps.clock()
    assessment = state["assessment"]
    result = verify_grounding(assessment, state.get("candidates", []))
    updated = assessment.model_copy(update={"invalid_citations": result.invalid_citations})
    return {
        "assessment": updated,
        "invalid": result.invalid_citations,
        "issues": result.issues,
        "trace": _step(
            state,
            step="verify",
            t_ms=(deps.clock() - started) * 1000,
            grounded=result.grounded,
            invalid=len(result.invalid_citations),
            issues=result.issues,
        ),
    }


def finalize(state: AgentState, deps: AgentDeps) -> dict[str, Any]:
    started = deps.clock()
    event = state["event"]
    assessment = state["assessment"]
    invalid = set(state.get("invalid", []))

    citations = [citation for citation in assessment.citations if citation.clause_id not in invalid]
    grounded = bool(citations) and not invalid

    severity = _clamp_severity(event.hazard, assessment.severity)
    confidence = assessment.confidence
    if invalid:
        confidence = round(confidence * 0.6, 3)
    needs_review = (
        not grounded
        or bool(invalid)
        or confidence < deps.settings.confidence_threshold
        or severity != assessment.severity
    )

    report = IncidentReport(
        event_id=event.event_id,
        hazard=event.hazard,
        hazard_label=event.hazard_label,
        severity=severity,
        summary=_summary(event, severity, citations),
        rationale=assessment.rationale or "No rationale returned.",
        required_actions=_actions(assessment, grounded),
        citations=citations,
        camera_id=event.camera_id,
        frame_ref=event.frame_ref,
        captured_at=event.captured_at,
        model=deps.llm.model,
        confidence=confidence,
        grounded=grounded,
        needs_human_review=needs_review,
        attempts=state.get("attempts", 1),
        latency_ms=int((deps.clock() - state.get("started_at", started)) * 1000),
        trace={
            "steps": _step(
                state,
                step="finalize",
                t_ms=(deps.clock() - started) * 1000,
                severity_floor_applied=severity != assessment.severity,
            ),
            "issues": state.get("issues", []),
        },
    )
    return {"report": report, "assessment": assessment.model_copy(update={"severity": severity})}


# --------------------------------------------------------------------------- #
# routing
# --------------------------------------------------------------------------- #
def make_router(deps: AgentDeps) -> Callable[[AgentState], str]:
    def route(state: AgentState) -> str:
        invalid = state.get("invalid", [])
        attempts = state.get("attempts", 0)
        if invalid and attempts <= deps.settings.max_assess_retries:
            return "repair"
        return "finalize"

    return route


# --------------------------------------------------------------------------- #
# coercion helpers
# --------------------------------------------------------------------------- #
def _to_assessment(
    payload: dict[str, Any], event: SafetyEvent, candidates: list[RetrievedChunk]
) -> Assessment:
    by_clause = {chunk.clause_id: chunk for chunk in candidates}
    citations: list[Citation] = []
    for raw in payload.get("citations") or []:
        if not isinstance(raw, dict):
            continue
        clause_id = str(raw.get("clause_id") or "").strip()
        if not clause_id:
            continue
        chunk = by_clause.get(clause_id)
        citations.append(
            Citation(
                clause_id=clause_id,
                title=str(raw.get("title") or (chunk.title if chunk else "")),
                source=str(raw.get("source") or (chunk.source if chunk else "policy")),
                quote=str(raw.get("quote") or ""),
            )
        )

    actions = [
        str(action).strip()
        for action in (payload.get("required_actions") or [])
        if str(action).strip()
    ]
    try:
        confidence = float(payload.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0

    return Assessment(
        hazard=event.hazard,
        severity=_parse_severity(payload.get("severity"), event.hazard),
        rationale=str(payload.get("rationale") or "").strip(),
        required_actions=[action for action in actions if action],
        citations=citations,
        confidence=max(0.0, min(1.0, confidence)),
    )


def _parse_severity(value: Any, hazard: HazardType) -> Severity:
    try:
        return Severity(str(value).lower())
    except ValueError:
        return Severity(SEVERITY_HINTS[hazard])


def _clamp_severity(hazard: HazardType, severity: Severity) -> Severity:
    floor = SEVERITY_FLOOR.get(hazard)
    if floor and SEVERITY_ORDER.index(severity) < SEVERITY_ORDER.index(floor):
        return floor
    return severity


def _summary(event: SafetyEvent, severity: Severity, citations: list[Citation]) -> str:
    when = event.captured_at.strftime("%Y-%m-%d %H:%M UTC")
    location = f" in zone '{event.zone}'" if event.zone else ""
    cited = ", ".join(citation.clause_id for citation in citations)
    tail = f" Policy basis: {cited}." if cited else " No policy clause could be grounded."
    return (
        f"{event.hazard_label} observed by {event.camera_id} at {when}{location}. "
        f"Assessed severity: {severity.value}.{tail}"
    )


def _actions(assessment: Assessment, grounded: bool) -> list[str]:
    actions = list(assessment.required_actions)
    if not grounded:
        actions.append("Route to a human reviewer before acting: no grounded citation.")
    return actions or ["Stop work and escalate to the site supervisor."]
