"""HTTP surface.

The important route is `POST /analyze`: it takes a *recorded observation*
payload rather than an image. That is what makes the reasoning system testable
and demoable without a GPU, and it is also how a real deployment integrates —
the edge box runs YOLO and ships structured observations.
"""

from __future__ import annotations

import json
import secrets
import tempfile
from pathlib import Path
from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.engine import make_url

from vigil import __version__
from vigil.api.deps import Services
from vigil.schemas import (
    FrameObservations,
    IncidentReport,
    IngestResult,
    SafetyEvent,
    SearchHit,
)
from vigil.vision.detector import DetectorError, yolo_available
from vigil.vision.events import generate_events

router = APIRouter()


def services(request: Request) -> Services:
    return request.app.state.services


def require_api_key(request: Request) -> None:
    """Optional bearer auth for write endpoints.

    Off by default (local demo). Set `VIGIL_API_KEY` in a deployed environment
    and every mutating route requires `Authorization: Bearer <key>`.
    """
    expected = services(request).settings.api_key
    if expected is None:
        return
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(token, expected.get_secret_value()):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "missing or invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        )


def check_upload(size: int, limit_mb: int, label: str) -> None:
    if size > limit_mb * 1024 * 1024:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            f"{label} exceeds the {limit_mb} MB upload limit",
        )


# --------------------------------------------------------------------------- #
# health
# --------------------------------------------------------------------------- #
def database_location(url: str) -> str:
    """Return a safe, human-readable database location (never a password)."""
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite":
        database = parsed.database or "vigil.db"
        if database in {":memory:", ""} or database.startswith("file:"):
            return database or "in-memory"
        return str(Path(database).expanduser().resolve())
    host = parsed.host or "localhost"
    port = f":{parsed.port}" if parsed.port else ""
    return f"{host}{port}/{parsed.database or 'vigil'}"


def local_path(value: str | Path) -> str:
    """Resolve a local path for display without failing on odd values."""
    try:
        return str(Path(value).expanduser().resolve())
    except OSError:
        return str(value)


@router.get("/health")
def health(request: Request) -> dict[str, object]:
    svc = services(request)
    from vigil.agent.graph import LANGGRAPH_AVAILABLE

    return {
        "status": "ok",
        "env": svc.settings.env,
        "version": __version__,
        "llm_backend": svc.settings.llm_backend,
        "llm_model": svc.agent.deps.llm.model,
        "embedding_backend": svc.settings.embedding_backend,
        "embedding_model": svc.settings.embedding_model,
        "vector_backend": svc.store.backend,
        "vector_location": (
            local_path(svc.settings.memory_store_path)
            if svc.store.backend == "memory"
            else "PostgreSQL (chunks table)"
        ),
        "database_backend": make_url(svc.settings.database_url).get_backend_name(),
        "database_location": database_location(svc.settings.database_url),
        "policies_location": local_path(svc.settings.policies_dir),
        "chunks": len(svc.store),
        "detector_model": Path(svc.settings.yolo_model).name,
        "langgraph": LANGGRAPH_AVAILABLE,
        "vision": yolo_available(),
    }


@router.get("/ready")
def ready(request: Request, response: Response) -> dict[str, object]:
    """Readiness probe: 200 only when the database and vector store answer."""
    svc = services(request)
    checks: dict[str, bool] = {}
    try:
        svc.repo.ping()
        checks["database"] = True
    except Exception:  # pragma: no cover - depends on a broken deployment
        checks["database"] = False
    try:
        len(svc.store)
        checks["vector_store"] = True
    except Exception:  # pragma: no cover - depends on a broken deployment
        checks["vector_store"] = False
    healthy = all(checks.values())
    response.status_code = status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE
    return {
        "status": "ready" if healthy else "not_ready",
        "checks": checks,
        "detector": yolo_available(),
    }


# --------------------------------------------------------------------------- #
# policy corpus
# --------------------------------------------------------------------------- #
@router.post(
    "/ingest",
    response_model=IngestResult,
    dependencies=[Depends(require_api_key)],
)
async def ingest(
    request: Request,
    files: Annotated[list[UploadFile], File(description="Policy files (.md, .txt, .pdf)")],
    replace: Annotated[bool, Form()] = False,
) -> IngestResult:
    svc = services(request)
    from vigil.rag.ingest import ingest_files

    with tempfile.TemporaryDirectory() as tmp:
        paths: list[Path] = []
        for upload in files:
            data = await upload.read()
            check_upload(len(data), svc.settings.max_upload_mb, upload.filename or "file")
            target = Path(tmp) / Path(upload.filename or "upload.md").name
            target.write_bytes(data)
            paths.append(target)
        try:
            result = ingest_files(paths, svc.store, svc.embedder, replace=replace)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    svc.retriever.invalidate()
    return result


@router.get("/search", response_model=SearchHit)
def search(
    request: Request,
    q: Annotated[str, Query(min_length=2, max_length=500)],
    k: Annotated[int, Query(ge=1, le=20)] = 5,
) -> SearchHit:
    svc = services(request)
    return SearchHit(query=q, chunks=svc.retriever.search(q, k=k), backend=svc.store.backend)


# --------------------------------------------------------------------------- #
# analysis
# --------------------------------------------------------------------------- #
@router.post(
    "/analyze",
    response_model=list[IncidentReport],
    dependencies=[Depends(require_api_key)],
)
def analyze(request: Request, observations: FrameObservations) -> list[IncidentReport]:
    """Analyse a recorded frame observation with no detector in the loop."""
    svc = services(request)
    events = generate_events(observations, ppe_iou_threshold=svc.settings.ppe_iou_threshold)
    reports = [svc.agent.analyze(event) for event in events]
    for event, report in zip(events, reports, strict=True):
        svc.repo.save_event(event)
        svc.repo.save_report(report)
    return reports


@router.post(
    "/analyze/events",
    response_model=list[IncidentReport],
    dependencies=[Depends(require_api_key)],
)
def analyze_events(request: Request, events: list[SafetyEvent]) -> list[IncidentReport]:
    """Analyse pre-built events — used when the edge device owns event logic."""
    svc = services(request)
    reports = [svc.agent.analyze(event) for event in events]
    for event, report in zip(events, reports, strict=True):
        svc.repo.save_event(event)
        svc.repo.save_report(report)
    return reports


@router.post("/analyze/image", dependencies=[Depends(require_api_key)])
async def analyze_image(
    request: Request,
    file: Annotated[UploadFile, File()],
    zones: Annotated[str | None, Form()] = None,
) -> dict[str, object]:
    svc = services(request)
    payload = await file.read()
    check_upload(len(payload), svc.settings.max_upload_mb, "image")
    if not yolo_available():
        raise HTTPException(
            status.HTTP_501_NOT_IMPLEMENTED,
            "ultralytics is not installed; install the vision extra "
            "or post observations to /analyze",
        )
    from vigil.vision.detector import build_detector

    zone_map = load_zones_str(zones) if zones else {}
    try:
        detector = build_detector(svc.settings)
        observations = detector.detect(
            payload, camera_id="upload", frame_ref=file.filename or "upload", zones=zone_map
        )
    except DetectorError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc

    events = generate_events(observations, ppe_iou_threshold=svc.settings.ppe_iou_threshold)
    reports = [svc.agent.analyze(event) for event in events]
    for event, report in zip(events, reports, strict=True):
        svc.repo.save_event(event)
        svc.repo.save_report(report)
    return {
        "frame": observ_repr(observations),
        "detections": [detection.model_dump() for detection in observations.detections],
        "events": [event.model_dump() for event in events],
        "reports": [report.model_dump() for report in reports],
    }


# --------------------------------------------------------------------------- #
# reports & review
# --------------------------------------------------------------------------- #
@router.get("/reports", response_model=list[IncidentReport])
def list_reports(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    needs_review: bool | None = None,
) -> list[IncidentReport]:
    return services(request).repo.list_reports(limit=limit, needs_review=needs_review)


@router.get("/reports/{event_id}")
def get_report(request: Request, event_id: str) -> dict[str, object]:
    repo = services(request).repo
    report = repo.get_report(event_id)
    if report is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "report not found")
    return {"report": report, "reviews": repo.reviews_for(event_id)}


@router.post("/reports/{event_id}/review", dependencies=[Depends(require_api_key)])
def review(
    request: Request,
    event_id: str,
    decision: Literal["approved", "rejected", "escalated"],
    reviewer: str = Query(default="unknown", max_length=128),
    note: str = Query(default="", max_length=2000),
) -> dict[str, str]:
    repo = services(request).repo
    if repo.get_report(event_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "report not found")
    repo.record_review(event_id, decision, reviewer=reviewer, note=note)
    return {"event_id": event_id, "status": decision}


@router.get("/stats")
def stats(request: Request) -> dict[str, object]:
    return services(request).repo.stats()


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def load_zones_str(raw: str) -> dict[str, list[tuple[float, float]]]:
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "zones must be valid JSON") from exc
    try:
        return {
            str(name): [(float(x), float(y)) for x, y in polygon]
            for name, polygon in payload.items()
        }
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "zones must be {name: [[x, y], ...]}"
        ) from exc


def observ_repr(observations: FrameObservations) -> dict[str, object]:
    return {
        "camera_id": observations.camera_id,
        "frame_ref": observations.frame_ref,
        "width": observations.width,
        "height": observations.height,
        "zones": list(observations.zones),
    }
