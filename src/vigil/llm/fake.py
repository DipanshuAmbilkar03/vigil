"""Deterministic offline LLM.

This is not a mock in the testing sense — it is a real, rule-based policy
responder. It exists so the full pipeline (retrieve -> assess -> verify ->
report) runs with no API key, which keeps CI fast and lets anyone clone the
repo and see the system work.

It reads the same prompt a real model would and emits the same JSON contract.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from vigil.policy_rules import clause_matches_hazard
from vigil.schemas import HazardType

_HAZARD_RE = re.compile(r"^hazard:\s*([a-z_]+)\s*$", re.MULTILINE)
_HINT_RE = re.compile(r"SEVERITY_HINT:\s*([a-z]+)")
_INVALID_RE = re.compile(r"INVALID_CITATIONS:\s*(.+)")
_SENTENCE_RE = re.compile(r"[^.!?]+[.!?]+")
_CANDIDATE_RE = re.compile(
    r"^clause_id:\s*([A-Za-z0-9._-]+)\s*\|\s*title:\s*([^\n|]+?)"
    r"(?:\s*\|\s*source:\s*([^\n]+?))?\s*$",
    re.MULTILINE,
)
_MAX_QUOTE_WORDS = 32

_GENERIC_TITLES = (
    "severity matrix",
    "purpose",
    "scope",
    "definitions",
    "record retention",
    "human review",
)

_ACTIONS: dict[HazardType, list[str]] = {
    HazardType.PPE_MISSING_HELMET: [
        "Remove the person from the work area until compliant head protection is worn.",
        "Record the corrective action against the cited clause.",
    ],
    HazardType.PPE_MISSING_VEST: [
        "Provide compliant high-visibility clothing before the next entry.",
        "Record the corrective action against the cited clause.",
    ],
    HazardType.PPE_MISSING_MASK: [
        "Provide a compliant face covering or respirator before the person continues work.",
        "Confirm the task risk assessment requires the face covering and record the action.",
    ],
    HazardType.UNAUTHORIZED_ZONE: [
        "Remove the person from the restricted zone and verify their authorisation.",
        "Record the corrective action against the cited clause.",
    ],
    HazardType.PEDESTRIAN_VEHICLE_PROXIMITY: [
        "Stop work in the affected area and re-establish pedestrian and plant segregation.",
        "Notify the site supervisor and record the corrective action against the cited clause.",
    ],
}


@dataclass(frozen=True)
class _Candidate:
    clause_id: str
    title: str
    source: str
    text: str


class FakeLLM:
    """Rule-based stand-in with the same output contract as a real model."""

    model = "fake-policy-responder"
    offline = True

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        json_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1200,
        image_data_url: str | None = None,
    ) -> str:
        candidates = _parse_candidates(prompt)
        hint_match = _HINT_RE.search(prompt)
        hint = hint_match.group(1) if hint_match else "medium"
        hazard_match = _HAZARD_RE.search(prompt)
        hazard = _parse_hazard(hazard_match.group(1) if hazard_match else "")

        invalid_match = _INVALID_RE.search(prompt)
        invalid = (
            {item.strip() for item in invalid_match.group(1).split(",") if item.strip()}
            if invalid_match
            else set()
        )

        available = [candidate for candidate in candidates if candidate.clause_id not in invalid]
        if not available:
            available = candidates
        chosen = _select_candidate(available, hazard)

        citations: list[dict[str, Any]] = []
        if chosen is not None:
            citations.append(
                {
                    "clause_id": chosen.clause_id,
                    "title": chosen.title.strip(),
                    "source": chosen.source.strip() or "policy",
                    "quote": _quote_from_text(chosen.text),
                }
            )

        default_actions = _ACTIONS[HazardType.PPE_MISSING_HELMET]
        actions = list(_ACTIONS[hazard] if hazard is not None else default_actions)
        if chosen is not None:
            rationale = (
                f"The observation matches {chosen.clause_id} ({chosen.title.strip()}). "
                "Severity follows the site severity matrix for this hazard type."
            )
        else:
            rationale = "No candidate clause matched the observed hazard; no citation is asserted."

        payload = {
            "severity": hint,
            "rationale": rationale,
            "required_actions": actions,
            "citations": citations,
            "confidence": 0.82 if citations else 0.35,
        }
        return json.dumps(payload)


def _parse_hazard(value: str) -> HazardType | None:
    try:
        return HazardType(value)
    except ValueError:
        return None


def _parse_candidates(prompt: str) -> list[_Candidate]:
    candidates: list[_Candidate] = []
    for block in prompt.split("\n---\n"):
        match = _CANDIDATE_RE.search(block)
        if not match:
            continue
        text_match = re.search(r"^text:\s*(.+)$", block, re.MULTILINE)
        candidates.append(
            _Candidate(
                clause_id=match.group(1).strip(),
                title=match.group(2).strip(),
                source=(match.group(3) or "").strip(),
                text=(text_match.group(1).strip() if text_match else ""),
            )
        )
    return candidates


def _select_candidate(candidates: list[_Candidate], hazard: HazardType | None) -> _Candidate | None:
    if not candidates:
        return None
    if hazard is None:
        return candidates[0]

    def score(candidate: _Candidate) -> tuple[float, int]:
        title_lower = candidate.title.lower()
        value = 0.0
        if clause_matches_hazard(hazard, candidate.title, candidate.text):
            value += 4.0
        if clause_matches_hazard(hazard, candidate.title, ""):
            value += 3.0
        if any(generic in title_lower for generic in _GENERIC_TITLES):
            value -= 1.5
        # Earlier retrieval ranks win ties.
        return value, -candidates.index(candidate)

    return max(candidates, key=score)


def _quote_from_text(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", text.replace("…", "")).strip()
    quote = ""
    for sentence in _SENTENCE_RE.findall(cleaned):
        candidate = f"{quote} {sentence.strip()}".strip()
        if quote and len(candidate.split()) > _MAX_QUOTE_WORDS:
            break
        quote = candidate
    return quote or " ".join(cleaned.split()[:_MAX_QUOTE_WORDS])


def _quote_for(clause_id: str, prompt: str) -> str:
    """Pull a short verbatim snippet for the clause, so the verifier has real work.

    The offline responder should quote whole sentences. A cut-off quote reads
    like a bug in the console even though it is verbatim, so prefer the first
    complete sentence and only add a second when the total stays concise.
    """
    pattern = re.compile(rf"^clause_id:\s*{re.escape(clause_id)}(?:\s*\|.*)?$", re.MULTILINE)
    for block in prompt.split("\n---\n"):
        if not pattern.search(block):
            continue
        match = re.search(r"text:\s*(.+)", block)
        if not match:
            return ""
        text = re.sub(r"\s+", " ", match.group(1).replace("…", "")).strip()
        return _quote_from_text(text)
    return ""


def parse_json_object(text: str) -> dict[str, Any]:
    """Extract the first JSON object from a model response.

    Models wrap JSON in prose or fences often enough that every caller needs
    this, so it lives next to the interface rather than being duplicated.
    """
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n", "", text)
        text = re.sub(r"\n```$", "", text).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError(f"no JSON object in model output: {text[:200]!r}") from None
        parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("model output JSON is not an object")
    return parsed
