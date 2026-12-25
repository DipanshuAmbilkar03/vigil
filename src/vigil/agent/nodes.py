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
from typing import Any, Literal, TypedDict

from vigil.agent.prompts import ASSESSMENT_SCHEMA, SYSTEM_PROMPT, build_assess_prompt
from vigil.agent.tools import build_query, enrich_citation, verify_grounding
from vigil.config import Settings
from vigil.llm import LLMClient, parse_json_object
from vigil.policy_rules import HAZARD_PRECAUTIONS, SEVERITY_FLOOR, SEVERITY_ORDER
from vigil.rag.retriever import HybridRetriever
from vigil.schemas import (
    SEVERITY_HINTS,
    Assessment,
    Citation,
    HazardType,
    IncidentReport,
    RetrievedChunk,
    RuleCheck,
    SafetyEvent,
    Severity,
)

__all__ = [
    "SEVERITY_FLOOR",
    "SEVERITY_ORDER",
    "AgentDeps",
    "AgentState",
    "assess",
    "build_rule_checks",
    "clamp_severity",
    "event_summary",
    "finalize",
    "make_router",
    "retrieve",
    "verify",
]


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

    raw = deps.llm.complete(
        system=SYSTEM_PROMPT,
        prompt=prompt,
        json_schema=ASSESSMENT_SCHEMA,
        max_tokens=deps.settings.llm_max_tokens,
    )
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
    by_clause = {chunk.clause_id: chunk for chunk in state.get("candidates", [])}

    citations = [
        enrich_citation(citation, by_clause.get(citation.clause_id), event.hazard)
        for citation in assessment.citations
        if citation.clause_id not in invalid
    ]
    # Keep reports readable: applicable, verified clauses first, at most 3.
    # (Stable sort preserves the model's ranking within each tier.)
    citations.sort(key=lambda c: (not c.applicable, not c.verified, not c.quote_verified))
    citations = citations[:3]
    grounded = bool(citations) and not invalid

    severity = clamp_severity(event.hazard, assessment.severity)
    confidence = assessment.confidence
    if invalid:
        confidence = round(confidence * 0.6, 3)
    floor_applied = severity != assessment.severity
    no_applicable_clause = grounded and not any(citation.applicable for citation in citations)
    needs_review = (
        not grounded
        or bool(invalid)
        or confidence < deps.settings.confidence_threshold
        or floor_applied
        or severity is Severity.CRITICAL
        or no_applicable_clause
    )
    checks = build_rule_checks(
        event,
        citations=citations,
        invalid=invalid,
        grounded=grounded,
        confidence=confidence,
        proposed_severity=assessment.severity,
        final_severity=severity,
        needs_human_review=needs_review,
        confidence_threshold=deps.settings.confidence_threshold,
    )

    report = IncidentReport(
        event_id=event.event_id,
        hazard=event.hazard,
        hazard_label=event.hazard_label,
        severity=severity,
        summary=event_summary(event),
        rationale=assessment.rationale or "No rationale returned.",
        required_actions=_actions(assessment, grounded, event.hazard),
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
        rule_checks=checks,
        trace={
            "steps": _step(
                state,
                step="finalize",
                t_ms=(deps.clock() - started) * 1000,
                severity_floor_applied=floor_applied,
                applicable=not no_applicable_clause,
            ),
            "issues": state.get("issues", []),
        },
    )
    return {"report": report, "assessment": assessment.model_copy(update={"severity": severity})}


def build_rule_checks(
    event: SafetyEvent,
    *,
    citations: list[Citation],
    invalid: set[str] | list[str],
    grounded: bool,
    confidence: float,
    proposed_severity: Severity | None,
    final_severity: Severity,
    needs_human_review: bool,
    confidence_threshold: float,
) -> list[RuleCheck]:
    """Deterministic checks shown alongside every report in the console."""
    invalid_ids = sorted(set(invalid))

    if invalid_ids:
        citation_check = RuleCheck(
            id="citation_resolution",
            label="Citation resolved",
            status="fail",
            detail="Rejected citations not in the retrieved corpus: " + ", ".join(invalid_ids),
        )
    elif grounded:
        resolved = ", ".join(
            f"{citation.clause_id} ({citation.title or 'policy clause'})" for citation in citations
        )
        citation_check = RuleCheck(
            id="citation_resolution",
            label="Citation resolved",
            status="pass",
            detail=f"Resolved to a retrieved clause: {resolved}.",
        )
    else:
        citation_check = RuleCheck(
            id="citation_resolution",
            label="Citation resolved",
            status="fail",
            detail="No citation resolved to a retrieved clause.",
        )

    verified_quotes = [citation for citation in citations if citation.quote_verified]
    if citations and len(verified_quotes) == len(citations):
        quote_check = RuleCheck(
            id="quote_verbatim",
            label="Verbatim quote",
            status="pass",
            detail="Every quote appears verbatim in the cited clause text.",
        )
    elif citations:
        bad = [citation.clause_id for citation in citations if not citation.quote_verified]
        quote_check = RuleCheck(
            id="quote_verbatim",
            label="Verbatim quote",
            status="fail",
            detail="Quote not found verbatim in clause text: " + ", ".join(bad) + ".",
        )
    else:
        quote_check = RuleCheck(
            id="quote_verbatim",
            label="Verbatim quote",
            status="fail",
            detail="No verifiable quote was returned.",
        )

    applicable = [citation for citation in citations if citation.applicable]
    if applicable:
        names = ", ".join(
            f"{citation.clause_id} ({citation.title or 'policy clause'})" for citation in applicable
        )
        applicability_check = RuleCheck(
            id="clause_applicability",
            label="Clause applicability",
            status="pass",
            detail=f"Clause topic matches {event.hazard_label.lower()}: {names}.",
        )
    elif citations:
        applicability_check = RuleCheck(
            id="clause_applicability",
            label="Clause applicability",
            status="warn",
            detail=(
                "Cited clauses do not clearly address "
                f"{event.hazard_label.lower()}; routed for human review."
            ),
        )
    else:
        applicability_check = RuleCheck(
            id="clause_applicability",
            label="Clause applicability",
            status="fail",
            detail="No citation available to establish the applicable policy clause.",
        )

    floor = SEVERITY_FLOOR.get(event.hazard)
    floor_applied = proposed_severity is not None and final_severity != proposed_severity
    if proposed_severity is None:
        severity_check = RuleCheck(
            id="severity_floor",
            label="Severity floor",
            status="warn",
            detail=f"Deterministic fallback severity {final_severity.value} applied.",
        )
    elif floor_applied:
        assert proposed_severity is not None
        severity_check = RuleCheck(
            id="severity_floor",
            label="Severity floor",
            status="warn",
            detail=(
                f"Model proposed {proposed_severity.value}; policy floor raised "
                f"severity to {final_severity.value}."
            ),
        )
    elif floor is not None:
        severity_check = RuleCheck(
            id="severity_floor",
            label="Severity floor",
            status="pass",
            detail=(
                f"Assessed {final_severity.value} meets the {floor.value} policy floor "
                "for this hazard."
            ),
        )
    else:
        severity_check = RuleCheck(
            id="severity_floor",
            label="Severity floor",
            status="pass",
            detail=f"Assessed severity {final_severity.value} has no lower-floor conflict.",
        )

    review_reasons: list[str] = []
    if proposed_severity is None:
        review_reasons.append("automated assessment unavailable")
    if not grounded:
        review_reasons.append("citation not grounded")
    if invalid_ids:
        review_reasons.append("invalid citation stripped")
    if confidence < confidence_threshold:
        review_reasons.append(
            f"confidence {confidence:.2f} below threshold {confidence_threshold:.2f}"
        )
    if floor_applied:
        review_reasons.append("severity raised to policy floor")
    if final_severity is Severity.CRITICAL:
        review_reasons.append("critical severity requires competent-person review")
    if grounded and not any(citation.applicable for citation in citations):
        review_reasons.append("applicable clause not clearly established")
    review_status: Literal["pass", "warn"]
    if needs_human_review:
        detail = "Routed to human review: " + "; ".join(dict.fromkeys(review_reasons)) + "."
        review_status = "warn"
    else:
        detail = "No mandatory human-review trigger; eligible for routine logging."
        review_status = "pass"
    review_check = RuleCheck(
        id="human_review",
        label="Human review routing",
        status=review_status,
        detail=detail,
    )

    return [citation_check, quote_check, applicability_check, severity_check, review_check]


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


def clamp_severity(hazard: HazardType, severity: Severity) -> Severity:
    floor = SEVERITY_FLOOR.get(hazard)
    if floor and SEVERITY_ORDER.index(severity) < SEVERITY_ORDER.index(floor):
        return floor
    return severity


def event_summary(event: SafetyEvent) -> str:
    when = event.captured_at.strftime("%Y-%m-%d %H:%M UTC")
    location = f" in zone '{event.zone}'" if event.zone else ""
    return f"{event.hazard_label} observed by {event.camera_id} at {when}{location}."


def _actions(assessment: Assessment, grounded: bool, hazard: HazardType) -> list[str]:
    # The deterministic immediate precaution always leads, so the reader
    # sees what to do right now before any model-written follow-ups.
    precaution = HAZARD_PRECAUTIONS[hazard]
    actions = [precaution] + [
        action
        for action in assessment.required_actions
        if action.strip().lower() != precaution.lower()
    ]
    if not grounded:
        actions.append("Route to a human reviewer before acting: no grounded citation.")
    return actions
