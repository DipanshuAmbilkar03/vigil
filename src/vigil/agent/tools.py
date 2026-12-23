"""Deterministic helpers the agent relies on.

Two things live here because they must be testable in isolation from any model:
query construction, and citation grounding verification.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from vigil.policy_rules import clause_matches_hazard
from vigil.schemas import Assessment, Citation, HazardType, RetrievedChunk, SafetyEvent

QUERY_HINTS: dict[HazardType, str] = {
    HazardType.PPE_MISSING_HELMET: "head protection helmet",
    HazardType.PPE_MISSING_VEST: "high visibility vest",
    HazardType.PPE_MISSING_MASK: "face covering mask respiratory protection",
    HazardType.UNAUTHORIZED_ZONE: "restricted zone authorisation",
    HazardType.PEDESTRIAN_VEHICLE_PROXIMITY: "pedestrian plant segregation",
}

_WS_RE = re.compile(r"\s+")
_NON_WORD_RE = re.compile(r"[^a-z0-9.\s]")


def build_query(event: SafetyEvent) -> str:
    parts = [
        event.hazard_label,
        event.hazard.value.replace("_", " "),
        QUERY_HINTS[event.hazard],
    ]
    if event.zone:
        parts.append(event.zone.replace("-", " "))
    return " ".join(parts)


def normalise_text(text: str) -> str:
    lowered = text.lower().replace("\u2019", "'")
    lowered = _NON_WORD_RE.sub(" ", lowered)
    return _WS_RE.sub(" ", lowered).strip()


def quote_supported(quote: str, source_text: str) -> bool:
    """A quote is supported when each of its segments appears verbatim.

    Models elide long passages with ellipses; each surviving segment must still
    be an exact substring of the source clause.
    """
    if not quote.strip():
        return False
    source = normalise_text(source_text)
    matched = False
    for segment in re.split(r"\.{3,}|…", quote):
        cleaned = normalise_text(segment)
        if len(cleaned) < 8:
            continue
        if cleaned not in source:
            return False
        matched = True
    # A quote made only of punctuation or tiny fragments is not evidence.
    return matched


def enrich_citation(
    citation: Citation, chunk: RetrievedChunk | None, hazard: HazardType
) -> Citation:
    """Attach authoritative clause text and verification flags to a citation."""
    if chunk is None:
        return citation.model_copy(update={"verified": False, "quote_verified": False})
    quote_verified = quote_supported(citation.quote, chunk.text)
    return citation.model_copy(
        update={
            "title": chunk.title or citation.title,
            "source": chunk.source or citation.source,
            "text": chunk.text,
            "section_path": chunk.section_path or chunk.title,
            "document_title": chunk.document_title,
            "document_owner": chunk.document_owner,
            "document_revision": chunk.document_revision,
            "document_status": chunk.document_status,
            "synthetic": chunk.synthetic,
            "verified": quote_verified,
            "quote_verified": quote_verified,
            "applicable": clause_matches_hazard(hazard, chunk.title, chunk.text),
        }
    )


@dataclass
class GroundingResult:
    grounded: bool
    invalid_citations: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)

    @property
    def has_citations(self) -> bool:
        return bool(self.invalid_citations) or not self.grounded


def verify_grounding(assessment: Assessment, candidates: list[RetrievedChunk]) -> GroundingResult:
    """Every citation must resolve to a retrieved clause with a verbatim quote."""
    by_clause = {chunk.clause_id: chunk for chunk in candidates}
    invalid: list[str] = []
    issues: list[str] = []

    for citation in assessment.citations:
        chunk = by_clause.get(citation.clause_id)
        if chunk is None:
            invalid.append(citation.clause_id)
            issues.append(f"{citation.clause_id}: not present in retrieved candidates")
            continue
        if not quote_supported(citation.quote, chunk.text):
            invalid.append(citation.clause_id)
            issues.append(f"{citation.clause_id}: quote not found verbatim in clause text")

    if not assessment.citations:
        issues.append("no citations returned")

    deduped = list(dict.fromkeys(invalid))
    return GroundingResult(
        grounded=not deduped and bool(assessment.citations),
        invalid_citations=deduped,
        issues=issues,
    )
