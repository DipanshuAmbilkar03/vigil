from __future__ import annotations

from datetime import UTC, datetime

import pytest

from vigil.agent.prompts import ASSESSMENT_SCHEMA, build_assess_prompt
from vigil.agent.service import ComplianceAgent
from vigil.agent.tools import build_query, quote_supported, verify_grounding
from vigil.llm.fake import FakeLLM
from vigil.schemas import (
    Assessment,
    Citation,
    FrameObservations,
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


def test_quote_supported_rejects_empty_or_ellipsis_only() -> None:
    assert not quote_supported("", chunk().text)
    assert not quote_supported("...", chunk().text)
    assert not quote_supported("…", chunk().text)
    assert not quote_supported("no", chunk().text)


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

    citation = report.citations[0]
    assert citation.clause_id == "HCS-2.2"
    assert citation.text and "Head protection is mandatory" in citation.text
    assert citation.document_title == "Meridian Construction — Site Safety Manual"
    assert citation.document_revision == "v3.2"
    assert citation.synthetic is True
    assert citation.verified is True
    assert citation.quote_verified is True
    assert citation.applicable is True

    checks = {check.id: check for check in report.rule_checks}
    assert set(checks) == {
        "citation_resolution",
        "quote_verbatim",
        "clause_applicability",
        "severity_floor",
        "human_review",
    }
    assert all(check.status == "pass" for check in checks.values())


def test_mask_hazard_cites_face_covering_clause(agent: ComplianceAgent) -> None:
    report = agent.analyze(make_event(HazardType.PPE_MISSING_MASK))
    assert report.grounded
    assert report.citations[0].clause_id == "HCS-2.5"
    assert report.citations[0].applicable is True
    assert report.severity is Severity.MEDIUM
    assert report.needs_human_review is False


def test_proximity_floor_is_critical_and_routes_to_review(agent: ComplianceAgent) -> None:
    report = agent.analyze(make_event(HazardType.PEDESTRIAN_VEHICLE_PROXIMITY))
    assert report.severity is Severity.CRITICAL
    assert report.grounded
    assert report.needs_human_review is True  # HCS-5.3: critical needs competent-person review
    checks = {check.id: check for check in report.rule_checks}
    assert checks["human_review"].status == "warn"
    assert "critical" in checks["human_review"].detail.lower()


def test_off_topic_citation_warns_and_routes_to_review(retriever, settings, scripted) -> None:
    event = make_event()
    candidates = retriever.search(build_query(event), k=8)
    retention = next(chunk for chunk in candidates if chunk.clause_id == "HCS-2.4")
    payload = {
        "severity": "high",
        "rationale": "Quoted the wrong clause.",
        "required_actions": ["Check manually."],
        "citations": [
            {
                "clause_id": retention.clause_id,
                "title": retention.title,
                "quote": " ".join(retention.text.split()[:12]),
            }
        ],
        "confidence": 0.9,
    }
    agent = ComplianceAgent(retriever, scripted([payload]), settings, engine="pipeline")
    report = agent.analyze(event)

    assert report.grounded is True
    assert report.citations[0].applicable is False
    assert report.needs_human_review is True
    checks = {check.id: check for check in report.rule_checks}
    assert checks["clause_applicability"].status == "warn"
    assert checks["human_review"].status == "warn"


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
    checks = {check.id: check for check in report.rule_checks}
    assert checks["severity_floor"].status == "warn"
    assert report.trace["steps"][-1]["severity_floor_applied"] is True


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


# --------------------------------------------------------------------------- #
# LLM-3: provider outages degrade safely
# --------------------------------------------------------------------------- #
class FailingLLM:
    model = "failing-provider"

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        json_schema=None,
        temperature=0.0,
        max_tokens=1200,
        image_data_url=None,
    ):
        from vigil.llm import LLMError

        raise LLMError("provider timeout")


class MalformedLLM:
    model = "malformed-provider"

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        json_schema=None,
        temperature=0.0,
        max_tokens=1200,
        image_data_url=None,
    ):
        return "not json at all"


@pytest.mark.parametrize("llm_cls", [FailingLLM, MalformedLLM])
def test_provider_failure_returns_safe_review_report(retriever, settings, llm_cls) -> None:
    agent = ComplianceAgent(retriever, llm_cls(), settings, engine="pipeline")
    event = make_event(HazardType.UNAUTHORIZED_ZONE, zone="excavation-restricted")

    report = agent.analyze(event)

    assert report.event_id == event.event_id
    assert report.grounded is False
    assert report.citations == []
    assert report.needs_human_review is True
    assert report.confidence == 0.0
    assert report.severity is Severity.HIGH  # deterministic floor survives the outage
    assert report.model == llm_cls.model
    assert "unavailable" in report.rationale.lower()
    assert report.required_actions
    assert report.trace["error"]["type"] in {"LLMError", "ValueError"}


def test_malformed_model_output_returns_safe_review_report(retriever, settings) -> None:
    agent = ComplianceAgent(retriever, MalformedLLM(), settings, engine="pipeline")
    report = agent.analyze(make_event())
    assert report.grounded is False
    assert report.needs_human_review is True
    assert report.severity is Severity.HIGH
    assert report.citations == []


def test_agent_passes_configured_token_budget(retriever, settings) -> None:
    from vigil.llm.fake import FakeLLM

    class RecordingLLM:
        model = "recording-provider"

        def __init__(self) -> None:
            self.max_tokens: int | None = None

        def complete(
            self,
            *,
            system: str,
            prompt: str,
            json_schema=None,
            temperature=0.0,
            max_tokens=1200,
            image_data_url=None,
        ):
            self.max_tokens = max_tokens
            return FakeLLM().complete(
                system=system,
                prompt=prompt,
                json_schema=json_schema,
                temperature=temperature,
                max_tokens=max_tokens,
            )

    llm = RecordingLLM()
    tuned = settings.model_copy(update={"llm_max_tokens": 4321})
    agent = ComplianceAgent(retriever, llm, tuned, engine="pipeline")
    agent.analyze(make_event())

    assert llm.max_tokens == 4321


def test_provider_failure_is_isolated_in_a_multi_event_frame(retriever, settings) -> None:
    from vigil.llm import LLMError
    from vigil.llm.fake import FakeLLM

    class FlakyLLM:
        model = "flaky-provider"

        def __init__(self) -> None:
            self.calls = 0

        def complete(
            self,
            *,
            system,
            prompt,
            json_schema=None,
            temperature=0.0,
            max_tokens=1200,
            image_data_url=None,
        ):
            self.calls += 1
            if self.calls == 2:
                raise LLMError("transient blip")
            return FakeLLM().complete(
                system=system,
                prompt=prompt,
                json_schema=json_schema,
                temperature=temperature,
                max_tokens=max_tokens,
                image_data_url=image_data_url,
            )

    agent = ComplianceAgent(retriever, FlakyLLM(), settings, engine="pipeline")
    frame = FrameObservations(
        camera_id="cam-1",
        frame_ref="frame.jpg",
        detections=[
            {"label": "person", "confidence": 0.9, "bbox": [0.1, 0.1, 0.3, 0.6]},
            {"label": "person", "confidence": 0.9, "bbox": [0.6, 0.1, 0.8, 0.6]},
        ],
    )

    reports = agent.analyze_frame(frame)

    assert len(reports) == 4  # two people x helmet + vest
    assert sum(report.grounded for report in reports) == 3
    failed = [report for report in reports if not report.grounded]
    assert len(failed) == 1
    assert failed[0].needs_human_review is True
    assert failed[0].citations == []


def test_report_leads_with_deterministic_precaution(retriever, settings) -> None:
    from vigil.policy_rules import HAZARD_PRECAUTIONS

    agent = ComplianceAgent(retriever, FakeLLM(), settings, engine="pipeline")
    report = agent.analyze(make_event())
    assert report.required_actions[0] == HAZARD_PRECAUTIONS[HazardType.PPE_MISSING_HELMET]
    # Citations are capped and applicable-first so reports stay readable.
    assert len(report.citations) <= 3
