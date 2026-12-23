"""Prompts and the structured-output schema.

The system prompt's only unusual feature is a hard citation contract: the model
may only cite clause identifiers that appear in the retrieved candidates. The
verifier enforces it in code, but stating it explicitly measurably reduces the
number of repair rounds.
"""

from __future__ import annotations

import json
from typing import Any

from vigil.schemas import SEVERITY_HINTS, RetrievedChunk, SafetyEvent

SYSTEM_PROMPT = """You are ClearCite, a construction site safety compliance analyst.

You receive one observed hazard and a list of candidate policy clauses retrieved
from the site safety manual. Produce a structured assessment.

Hard rules:
1. Cite ONLY clause identifiers that appear in CANDIDATE CLAUSES. Never invent,
   complete, or infer a clause number. If nothing is relevant, return no citations.
2. Every citation must include a short verbatim quote from that clause's text.
3. Severity must follow the site matrix implied by the cited clause. Escalate one
   level when a person is in a restricted zone or near moving plant.
4. If the evidence is ambiguous or the candidate clauses only partially apply,
   lower confidence below 0.6 rather than guessing.
5. Respond with JSON only. No prose outside the object.
"""

ASSESSMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["severity", "rationale", "required_actions", "citations", "confidence"],
    "properties": {
        "severity": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
        "rationale": {"type": "string"},
        "required_actions": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
        "citations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["clause_id", "title", "quote"],
                "properties": {
                    "clause_id": {"type": "string"},
                    "title": {"type": "string"},
                    "quote": {"type": "string"},
                },
            },
        },
    },
}


def format_candidates(chunks: list[RetrievedChunk]) -> str:
    blocks: list[str] = []
    for chunk in chunks:
        body = chunk.text if len(chunk.text) <= 700 else chunk.text[:700] + "…"
        blocks.append(
            f"clause_id: {chunk.clause_id} | title: {chunk.title} | source: {chunk.source}\n"
            f"text: {body}"
        )
    return "\n---\n".join(blocks) if blocks else "(no candidate clauses retrieved)"


def build_assess_prompt(
    event: SafetyEvent,
    candidates: list[RetrievedChunk],
    *,
    invalid_citations: list[str] | None = None,
) -> str:
    parts = [
        "OBSERVED HAZARD",
        f"hazard: {event.hazard.value}",
        f"SEVERITY_HINT: {SEVERITY_HINTS[event.hazard]}",
        f"zone: {event.zone or 'unzoned'}",
        f"description: {event.description}",
        f"evidence: {json.dumps(event.evidence, sort_keys=True)}",
        "",
        "CANDIDATE CLAUSES",
        format_candidates(candidates),
    ]
    if invalid_citations:
        parts.extend(
            [
                "",
                "REPAIR INSTRUCTION",
                "The previous answer cited clauses that are not in the candidates or whose "
                "quotes could not be verified.",
                "INVALID_CITATIONS: " + ", ".join(invalid_citations),
                "Cite only valid candidates from the list above.",
            ]
        )
    return "\n".join(parts)
