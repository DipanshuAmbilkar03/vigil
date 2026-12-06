"""Domain contracts.

Everything that crosses a module boundary is a Pydantic model defined here.
The vision layer emits `FrameObservations`, the event layer turns those into
`SafetyEvent`s, and the agent consumes a `SafetyEvent` and produces an
`IncidentReport` with `Citation`s.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field

# Normalised coordinates: (x1, y1, x2, y2) in 0..1 image space.
BBox = tuple[float, float, float, float]
Point = tuple[float, float]
Polygon = list[Point]


# --------------------------------------------------------------------------- #
# perception
# --------------------------------------------------------------------------- #
class Detection(BaseModel):
    model_config = ConfigDict(frozen=True)

    label: str
    confidence: float = Field(ge=0.0, le=1.0)
    bbox: BBox
    track_id: int | None = None


class FrameObservations(BaseModel):
    """Raw output of the detector plus the zone map it was scored against."""

    camera_id: str = "cam-01"
    frame_ref: str
    captured_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    width: int = 1920
    height: int = 1080
    detections: list[Detection] = Field(default_factory=list)
    zones: dict[str, Polygon] = Field(default_factory=dict)


class HazardType(StrEnum):
    PPE_MISSING_HELMET = "ppe_missing_helmet"
    PPE_MISSING_VEST = "ppe_missing_vest"
    UNAUTHORIZED_ZONE = "unauthorized_zone"
    PEDESTRIAN_VEHICLE_PROXIMITY = "pedestrian_vehicle_proximity"


#: Human-readable label and default severity hint per hazard. Severity is
#: *proposed* by perception and *decided* by the agent from policy text.
HAZARD_LABELS: dict[HazardType, str] = {
    HazardType.PPE_MISSING_HELMET: "Person without head protection",
    HazardType.PPE_MISSING_VEST: "Person without high-visibility vest",
    HazardType.UNAUTHORIZED_ZONE: "Person in a restricted zone",
    HazardType.PEDESTRIAN_VEHICLE_PROXIMITY: "Pedestrian close to moving plant",
}

SEVERITY_HINTS: dict[HazardType, str] = {
    HazardType.PPE_MISSING_HELMET: "high",
    HazardType.PPE_MISSING_VEST: "medium",
    HazardType.UNAUTHORIZED_ZONE: "high",
    HazardType.PEDESTRIAN_VEHICLE_PROXIMITY: "critical",
}


class SafetyEvent(BaseModel):
    """A single, structured, machine-checkable hazard observation."""

    event_id: str
    hazard: HazardType
    camera_id: str
    frame_ref: str
    captured_at: datetime
    zone: str | None = None
    subject_bbox: BBox | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    description: str = ""
    evidence: dict[str, Any] = Field(default_factory=dict)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def hazard_label(self) -> str:
        return HAZARD_LABELS[self.hazard]


# --------------------------------------------------------------------------- #
# retrieval
# --------------------------------------------------------------------------- #
class ChunkRecord(BaseModel):
    chunk_id: str
    clause_id: str
    title: str
    text: str
    source: str
    section_path: str = ""


class RetrievedChunk(ChunkRecord):
    score: float = 0.0
    vector_score: float | None = None
    bm25_score: float | None = None
    rank: int = 0


class SearchHit(BaseModel):
    query: str
    chunks: list[RetrievedChunk]
    backend: str


class IngestResult(BaseModel):
    files: int
    chunks: int
    backend: str
    sources: list[str]


# --------------------------------------------------------------------------- #
# reasoning
# --------------------------------------------------------------------------- #
class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class Citation(BaseModel):
    clause_id: str
    title: str
    source: str
    quote: str
    score: float | None = None


class Assessment(BaseModel):
    """Structured output of the reasoning step — validated, never free text."""

    hazard: HazardType
    severity: Severity
    rationale: str
    required_actions: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    needs_human_review: bool = False
    invalid_citations: list[str] = Field(default_factory=list)


class IncidentReport(BaseModel):
    event_id: str
    hazard: HazardType
    hazard_label: str
    severity: Severity
    summary: str
    rationale: str
    required_actions: list[str]
    citations: list[Citation]
    camera_id: str
    frame_ref: str
    captured_at: datetime
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    model: str = "unknown"
    confidence: float = 0.0
    grounded: bool = False
    needs_human_review: bool = False
    attempts: int = 1
    latency_ms: int = 0
    trace: dict[str, Any] = Field(default_factory=dict)
