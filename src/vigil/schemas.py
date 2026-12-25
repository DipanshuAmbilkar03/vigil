"""Domain contracts.

Everything that crosses a module boundary is a Pydantic model defined here.
The vision layer emits `FrameObservations`, the event layer turns those into
`SafetyEvent`s, and the agent consumes a `SafetyEvent` and produces an
`IncidentReport` with `Citation`s.
"""

from __future__ import annotations

import base64
import binascii
import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

# Normalised coordinates: (x1, y1, x2, y2) in 0..1 image space.
BBox = tuple[float, float, float, float]
Point = tuple[float, float]
Polygon = list[Point]


def display_source(value: Any) -> Any:
    """Reduce a policy ``source`` to its basename for display.

    Sources are ingested from absolute server paths (e.g.
    ``/root/data/policies/site-safety-manual.md`` on Modal); API responses
    must never leak the filesystem layout, so every model that carries a
    source normalises it to the file name at validation time. This covers
    stored rows too: they are revalidated on read.
    """
    if not isinstance(value, str):
        return value
    cleaned = value.strip().replace("\\", "/").rstrip("/")
    if not cleaned:
        return value
    return cleaned.rsplit("/", 1)[-1] or cleaned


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
    PPE_MISSING_MASK = "ppe_missing_mask"
    UNAUTHORIZED_ZONE = "unauthorized_zone"
    PEDESTRIAN_VEHICLE_PROXIMITY = "pedestrian_vehicle_proximity"


#: Human-readable label and default severity hint per hazard. Severity is
#: *proposed* by perception and *decided* by the agent from policy text.
HAZARD_LABELS: dict[HazardType, str] = {
    HazardType.PPE_MISSING_HELMET: "Person without head protection",
    HazardType.PPE_MISSING_VEST: "Person without high-visibility vest",
    HazardType.PPE_MISSING_MASK: "Person without face covering",
    HazardType.UNAUTHORIZED_ZONE: "Person in a restricted zone",
    HazardType.PEDESTRIAN_VEHICLE_PROXIMITY: "Pedestrian close to moving plant",
}

SEVERITY_HINTS: dict[HazardType, str] = {
    HazardType.PPE_MISSING_HELMET: "high",
    HazardType.PPE_MISSING_VEST: "medium",
    HazardType.PPE_MISSING_MASK: "medium",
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
    document_title: str = ""
    document_owner: str = ""
    document_revision: str = ""
    document_status: str = ""
    synthetic: bool = False

    @field_validator("source", mode="before")
    @classmethod
    def _basename_source(cls, value: Any) -> Any:
        return display_source(value)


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

    @field_validator("sources", mode="before")
    @classmethod
    def _basename_sources(cls, value: Any) -> Any:
        if isinstance(value, list):
            return [display_source(item) for item in value]
        return value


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
    # Authoritative clause metadata, filled in after verification so the
    # console can render a complete regulation card without another request.
    text: str = ""
    document_title: str = ""
    document_owner: str = ""
    document_revision: str = ""
    document_status: str = ""
    section_path: str = ""
    synthetic: bool = False
    verified: bool = False
    quote_verified: bool = False
    applicable: bool = False

    @field_validator("source", mode="before")
    @classmethod
    def _basename_source(cls, value: Any) -> Any:
        return display_source(value)


class RuleCheck(BaseModel):
    """One deterministic post-assessment check, rendered as a badge in the UI."""

    id: str
    label: str
    status: Literal["pass", "warn", "fail"]
    detail: str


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
    rule_checks: list[RuleCheck] = Field(default_factory=list)
    trace: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# policy library
# --------------------------------------------------------------------------- #
class PolicyClause(BaseModel):
    chunk_id: str = ""
    clause_id: str
    title: str
    text: str
    source: str
    section_path: str = ""
    document_title: str = ""
    document_owner: str = ""
    document_revision: str = ""
    document_status: str = ""
    synthetic: bool = False
    hazards: list[str] = Field(default_factory=list)

    @field_validator("source", mode="before")
    @classmethod
    def _basename_source(cls, value: Any) -> Any:
        return display_source(value)


class PolicyDocument(BaseModel):
    title: str
    source: str
    owner: str = ""
    revision: str = ""
    status: str = ""
    synthetic: bool = False
    clause_count: int = 0
    clauses: list[PolicyClause] = Field(default_factory=list)

    @field_validator("source", mode="before")
    @classmethod
    def _basename_source(cls, value: Any) -> Any:
        return display_source(value)


class PolicyLibrary(BaseModel):
    documents: list[PolicyDocument] = Field(default_factory=list)
    clause_count: int = 0
    synthetic: bool = False
    notice: str = ""


# --------------------------------------------------------------------------- #
# policy copilot chat
# --------------------------------------------------------------------------- #
ChatAction = Annotated[str, Field(max_length=240)]
ChatClauseId = Annotated[str, Field(max_length=32)]
MAX_CHAT_IMAGE_DATA_URL_CHARS = 2_500_000
_CHAT_IMAGE_DATA_URL_RE = re.compile(r"^data:image/(?:jpeg|png|webp);base64,[A-Za-z0-9+/]+={0,2}$")


class ChatTurn(BaseModel):
    """One prior message in a policy chat; assistant turns are kept for context."""

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class ChatFinding(BaseModel):
    """A compact snapshot of one analyzed finding sent to policy chat."""

    hazard: str = Field(default="", max_length=64)
    hazard_label: str = Field(default="", max_length=160)
    severity: str = Field(default="", max_length=16)
    summary: str = Field(default="", max_length=600)
    required_actions: list[ChatAction] = Field(default_factory=list, max_length=8)
    clause_ids: list[ChatClauseId] = Field(default_factory=list, max_length=8)
    needs_human_review: bool = False


class ChatContext(BaseModel):
    """What the current photo shows, sent by the console for grounded answers."""

    frame_ref: str = Field(default="", max_length=256)
    description: str = Field(default="", max_length=1500)
    findings: list[ChatFinding] = Field(default_factory=list, max_length=12)
    # Optional bounded thumbnail of the active photo. The console re-encodes it
    # as a metadata-free JPEG so the configured model can answer visual
    # questions; it is never returned in a reply or persisted by chat.
    image_data_url: str = Field(
        default="",
        max_length=MAX_CHAT_IMAGE_DATA_URL_CHARS,
        repr=False,
    )

    @field_validator("image_data_url")
    @classmethod
    def _validate_image_data_url(cls, value: str) -> str:
        if not value:
            return ""
        if not _CHAT_IMAGE_DATA_URL_RE.match(value):
            raise ValueError(
                "image_data_url must be a base64 image/jpeg, image/png, or image/webp data URL"
            )
        try:
            base64.b64decode(value.split(",", 1)[1], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("image_data_url contains invalid base64 data") from exc
        return value


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=8)
    context: ChatContext = Field(default_factory=ChatContext)

    @field_validator("message")
    @classmethod
    def _clean_message(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("message must not be empty")
        return cleaned


class ChatReply(BaseModel):
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    follow_up_questions: list[str] = Field(default_factory=list)
    grounded: bool = False
    mode: Literal["local", "model"] = "local"
    model: str = "local-policy-responder"
    notice: str = ""
