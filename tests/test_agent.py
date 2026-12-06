from __future__ import annotations

from datetime import UTC, datetime

import pytest

from vigil.agent.prompts import ASSESSMENT_SCHEMA, build_assess_prompt
from vigil.agent.service import ComplianceAgent
from vigil.agent.tools import build_query, quote_supported, verify_grounding
from vigil.schemas import (
    Assessment,
    Citation,
    HazardType,
    RetrievedChunk,
    SafetyEvent,
    Severity,
)


def make_event(hazard: HazardType = HazardType.PPE_MISSING_HELMET, **overrides) -> SafetyEvent:
    payload = {
        "event_id": "evt-1",
        "hazard": hazard,
        "camera_id": "cam-north-03",
        "frame_ref": "frame.jpg",
        "captured_at": datetime(2026, 11, 18, 9, 14, 22, tzinfo=UTC),
        "zone": "excavation-restricted" if hazard is HazardType.UNAUTHORIZED_ZONE else None,
        "confidence": 0.9,
        "description": "Person without head protection",
        "evidence": {"helmet_detections": 0},
    }
    payload.update(overrides)
    return SafetyEvent(**payload)


def chunk(
    clause_id: str = "HCS-2.2",
    text: str = "Head protection is mandatory in every controlled work area.",
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=f"{clause_id}#0",
        clause_id=clause_id,
        title="Head protection",
        text=text,
        source="manual.md",
    )


# --------------------------------------------------------------------------- #
# grounding
# --------------------------------------------------------------------------- #
def test_quote_supported_accepts_verbatim_fragment() -> None:
    assert quote_supported("mandatory in every controlled work area", chunk().text)


def test_quote_supported_rejects_paraphrase() -> None:
    assert not quote_supported("helmets are required at all times on site", chunk().text)


def test_quote_supported_handles_ellipsis_segments() -> None:
    assert quote_supported(
        "Head protection is mandatory ... every controlled work area", chunk().text
    )


def test_verify_grounding_flags_unknown_clause() -> None:
    assessment = Assessment(
        hazard=HazardType.PPE_MISSING_HELMET,
        severity=Severity.HIGH,
        rationale="r",
        citations=[Citation(clause_id="HCS-9.9", title="", source="", quote="anything")],
    )
    result = verify_grounding(assessment, [chunk()])
    assert not result.grounded
    assert result.invalid_citations == ["HCS-9.9"]


def test_verify_grounding_flags_unverifiable_quote() -> None:
    assessment = Assessment(
        hazard=HazardType.PPE_MISSING_HELMET,
        severity=Severity.HIGH,
        rationale="r",
        citations=[Citation(clause_id="HCS-2.2", title="", source="", quote="invented sentence")],
    )
    result = verify_grounding(assessment, [chunk()])
    assert result.invalid_citations == ["HCS-2.2"]


def test_verify_grounding_flags_missing_citations() -> None:
    assessment = Assessment(
        hazard=HazardType.PPE_MISSING_HELMET, severity=Severity.HIGH, rationale="r"
    )
    result = verify_grounding(assessment, [chunk()])
    assert not result.grounded
    assert "no citations returned" in result.issues


def test_verify_grounding_accepts_supported_citation() -> None:
    assessment = Assessment(
        hazard=HazardType.PPE_MISSING_HELMET,
        severity=Severity.HIGH,
        rationale="r",
        citations=[Citation(clause_id="HCS-2.2", title="", source="", quote=chunk().text)],
    )
    assert verify_grounding(assessment, [chunk()]).grounded


# --------------------------------------------------------------------------- #
# query construction and prompt shape
# --------------------------------------------------------------------------- #
def test_build_query_includes_hazard_and_zone() -> None:
    query = build_query(make_event(HazardType.UNAUTHORIZED_ZONE))
    assert "restricted zone" in query.lower()
    assert "excavation restricted" in query.lower()


def test_prompt_lists_every_candidate_clause() -> None:
    prompt = build_assess_prompt(
        make_event(), [chunk("HCS-2.2"), chunk("HCS-5.2", "Severity matrix text")]
    )
    assert "clause_id: HCS-2.2" in prompt
    assert "clause_id: HCS-5.2" in prompt


def test_schema_is_strict_json_schema() -> None:
    assert ASSESSMENT_SCHEMA["additionalProperties"] is False
    assert set(ASSESSMENT_SCHEMA["required"]) == set(ASSESSMENT_SCHEMA["properties"])


# --------------------------------------------------------------------------- #
# whole graph
# --------------------------------------------------------------------------- #
def test_fake_pipeline_produces_grounded_report(agent: ComplianceAgent) -> None:
    report = agent.analyze(make_event())
    assert report.grounded
    assert report.citations
    assert report.severity is Severity.HIGH
    assert not report.needs_human_review
    assert report.attempts == 1
    assert report.trace["steps"]


def test_repair_round_recovers_from_a_fabricated_citation(retriever, settings, scripted) -> None:
    event = make_event()
    candidates = retriever.search(build_query(event), k=8)
    good = candidates[0]
    valid_payload = {
        "severity": "high",
        "rationale": "Grounded.",
        "required_actions": ["Remove the person."],
        "citations": [
            {
                "clause_id": good.clause_id,
                "title": good.title,
                "quote": " ".join(good.text.split()[:12]),
            }
        ],
        "confidence": 0.9,
    }
    fabricated = {
        "severity": "high",
        "rationale": "Confident but wrong.",
        "required_actions": [],
        "citations": [{"clause_id": "HCS-9.9", "title": "Ghost", "quote": "not in any document"}],
        "confidence": 0.95,
    }

    llm = scripted([fabricated, valid_payload])
    agent = ComplianceAgent(retriever, llm, settings, engine="pipeline")
    report = agent.analyze(event)

    assert len(llm.calls) == 2
    assert report.attempts == 2
    assert report.grounded
    assert [citation.clause_id for citation in report.citations] == [good.clause_id]
    assert "INVALID_CITATIONS: HCS-9.9" in llm.calls[1]


def test_persistent_hallucination_is_stripped_and_escalated(retriever, settings, scripted) -> None:
    fabricated = {
        "severity": "high",
        "rationale": "Wrong.",
        "required_actions": [],
        "citations": [{"clause_id": "HCS-9.9", "title": "Ghost", "quote": "nope"}],
        "confidence": 0.95,
    }
    llm = scripted([fabricated])
    agent = ComplianceAgent(retriever, llm, settings, engine="pipeline")
    report = agent.analyze(make_event())

    assert report.citations == []
    assert not report.grounded
    assert report.needs_human_review
    assert report.attempts == 2  # one repair round, then give up
    assert any("human reviewer" in action for action in report.required_actions)


def test_severity_floor_cannot_be_prompted_away(retriever, settings, scripted) -> None:
    event = make_event(HazardType.UNAUTHORIZED_ZONE)
    candidates = retriever.search(build_query(event), k=8)
    payload = {
        "severity": "low",
        "rationale": "Under-played.",
        "required_actions": [],
        "citations": [
            {
                "clause_id": candidates[0].clause_id,
                "title": candidates[0].title,
                "quote": " ".join(candidates[0].text.split()[:10]),
            }
        ],
        "confidence": 0.9,
    }
    agent = ComplianceAgent(retriever, scripted([payload]), settings, engine="pipeline")
    report = agent.analyze(event)

    assert report.severity is Severity.HIGH
    assert report.needs_human_review


def test_low_confidence_forces_review(retriever, settings, scripted) -> None:
    event = make_event()
    candidates = retriever.search(build_query(event), k=8)
    payload = {
        "severity": "medium",
        "rationale": "Unsure.",
        "required_actions": ["Check manually."],
        "citations": [
            {
                "clause_id": candidates[0].clause_id,
                "title": candidates[0].title,
                "quote": " ".join(candidates[0].text.split()[:10]),
            }
        ],
        "confidence": 0.31,
    }
    agent = ComplianceAgent(retriever, scripted([payload]), settings, engine="pipeline")
    report = agent.analyze(event)
    assert report.needs_human_review


def test_langgraph_and_pipeline_agree(retriever, settings) -> None:
    from vigil.agent.graph import LANGGRAPH_AVAILABLE, run_graph
    from vigil.agent.nodes import AgentDeps
    from vigil.agent.pipeline import run_pipeline
    from vigil.llm.fake import FakeLLM

    if not LANGGRAPH_AVAILABLE:
        pytest.skip("langgraph not installed")

    event = make_event()
    deps = AgentDeps(retriever=retriever, llm=FakeLLM(), settings=settings)
    pipeline_report = run_pipeline(event, deps)
    graph_report = run_graph(event, deps)

    assert pipeline_report.grounded == graph_report.grounded
    assert pipeline_report.severity == graph_report.severity
    assert [c.clause_id for c in pipeline_report.citations] == [
        c.clause_id for c in graph_report.citations
    ]
