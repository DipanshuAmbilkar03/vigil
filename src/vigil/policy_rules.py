"""Deterministic policy-rule metadata shared by the agent, API and console.

Retrieval decides what *might* apply; these tables encode the guardrails that
must hold regardless of which LLM is in use: minimum severity per hazard, the
topic vocabulary used to check whether a cited clause is actually about the
observed hazard, and the clause-to-hazard tags shown in the policy library.
"""

from __future__ import annotations

from vigil.schemas import HAZARD_LABELS, HazardType, Severity

#: Vocabulary that makes a clause topically applicable to a hazard. Kept
#: deliberately broad enough for either the demo manual or a customer's own
#: ingested policy documents.
HAZARD_TOPICS: dict[HazardType, tuple[str, ...]] = {
    HazardType.PPE_MISSING_HELMET: (
        "head protection",
        "helmet",
        "hard hat",
        "hardhat",
    ),
    HazardType.PPE_MISSING_VEST: (
        "high-visibility",
        "high visibility",
        "hi-vis",
        "hi vis",
        "vest",
        "reflective",
        "warning garment",
    ),
    HazardType.PPE_MISSING_MASK: (
        "face covering",
        "mask",
        "respirator",
        "respiratory protection",
    ),
    HazardType.UNAUTHORIZED_ZONE: (
        "restricted zone",
        "authorisation",
        "authorization",
        "permit to work",
        "unauthorised entry",
        "unauthorized entry",
    ),
    HazardType.PEDESTRIAN_VEHICLE_PROXIMITY: (
        "segregation",
        "pedestrian",
        "moving plant",
        "operating envelope",
        "powered plant",
        "exclusion envelope",
        "banksman",
    ),
}

#: Minimum severity for a hazard, enforced in code after the model responds.
#: A model can escalate but cannot downplay these findings below the floor.
SEVERITY_FLOOR: dict[HazardType, Severity] = {
    HazardType.PPE_MISSING_HELMET: Severity.HIGH,
    HazardType.PPE_MISSING_VEST: Severity.MEDIUM,
    HazardType.PPE_MISSING_MASK: Severity.MEDIUM,
    HazardType.UNAUTHORIZED_ZONE: Severity.HIGH,
    HazardType.PEDESTRIAN_VEHICLE_PROXIMITY: Severity.CRITICAL,
}

SEVERITY_ORDER = [Severity.LOW, Severity.MEDIUM, Severity.HIGH, Severity.CRITICAL]

#: Immediate precaution per hazard. Always the first required action in a
#: report, so the person reading it sees what to do *now* before any
#: paperwork. Deterministic — independent of which LLM wrote the rationale.
HAZARD_PRECAUTIONS: dict[HazardType, str] = {
    HazardType.PPE_MISSING_HELMET: (
        "Keep the person out of the work area until they are wearing a compliant "
        "helmet (chin strap fastened)."
    ),
    HazardType.PPE_MISSING_VEST: (
        "Provide a compliant high-visibility vest before the person continues work."
    ),
    HazardType.PPE_MISSING_MASK: (
        "Move the person out of the dusty area and provide a properly fitted "
        "face covering or respirator before work continues."
    ),
    HazardType.UNAUTHORIZED_ZONE: (
        "Remove the person from the restricted zone immediately and verify their authorisation."
    ),
    HazardType.PEDESTRIAN_VEHICLE_PROXIMITY: (
        "Stop work in the affected area and re-establish pedestrian and plant segregation."
    ),
}


def clause_matches_hazard(hazard: HazardType, title: str, text: str) -> bool:
    haystack = f"{title} {text}".lower()
    return any(topic in haystack for topic in HAZARD_TOPICS[hazard])


def clause_hazards(title: str, text: str) -> list[str]:
    """Hazard tags for a clause, used by the policy library and citation cards."""
    return [hazard.value for hazard in HazardType if clause_matches_hazard(hazard, title, text)]


def severity_floor_detail(hazard: HazardType) -> str:
    floor = SEVERITY_FLOOR[hazard]
    label = HAZARD_LABELS[hazard].lower()
    return f"Policy floor for {label} is {floor.value}; a model cannot assess it lower."
