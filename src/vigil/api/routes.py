"""HTTP surface.

The important route is `POST /analyze`: it takes a *recorded observation*
payload rather than an image. That is what makes the reasoning system testable
and demoable without a GPU, and it is also how a real deployment integrates —
the edge box runs YOLO and ships structured observations.
"""

from __future__ import annotations

import json
import re
import secrets
import tempfile
from dataclasses import dataclass
from functools import lru_cache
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
from fastapi import (
    Path as PathParam,
)
from pydantic import BaseModel, Field
from sqlalchemy.engine import make_url
from starlette.concurrency import run_in_threadpool

from vigil import __version__
from vigil.api.auth import (
    COOKIE_NAME,
    clear_session_cookie,
    hash_password,
    issue_session,
    issue_user_session,
    password_matches,
    revoke_any_session,
    same_origin,
    session_valid,
    set_session_cookie,
    user_session_valid,
    verify_password,
)
from vigil.api.deps import Services
from vigil.config import Settings
from vigil.db import Repository
from vigil.policy_library import build_policy_library, hydrate_report_citations
from vigil.schemas import (
    ChatReply,
    ChatRequest,
    FrameObservations,
    IncidentReport,
    IngestResult,
    PolicyLibrary,
    SafetyEvent,
    SearchHit,
)
from vigil.vision.detector import DetectorError, yolo_available
from vigil.vision.events import generate_events
from vigil.vision.image_input import ImageInputError, prepare_image

router = APIRouter()


def services(request: Request) -> Services:
    return request.app.state.services


def _bearer_token(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token if scheme.lower() == "bearer" else ""


def _bearer_valid(request: Request) -> bool:
    expected = services(request).settings.api_key
    if expected is None:
        return False
    return secrets.compare_digest(_bearer_token(request), expected.get_secret_value())


@dataclass(frozen=True)
class Principal:
    role: Literal["admin", "user", "open"]
    method: Literal["open", "bearer", "admin_session", "user_session"]
    user_id: int | None = None
    email: str | None = None


def auth_required_for(settings: Settings, repo: Repository) -> bool:
    """Whether anonymous callers are locked out of stored data.

    A credential-free local dev workspace stays open only while it has no
    normal user accounts; production never runs open, and creating an account
    immediately closes anonymous access to the shared workspace.
    """
    return settings.auth_required or settings.env == "prod" or repo.user_count() > 0


def _resolve_principal(request: Request) -> Principal | None:
    svc = services(request)
    settings = svc.settings
    if _bearer_valid(request):
        return Principal("admin", "bearer")
    cookie = request.cookies.get(COOKIE_NAME)
    if settings.admin_password is not None and session_valid(settings, svc.repo, cookie):
        return Principal("admin", "admin_session")
    user_session = user_session_valid(settings, svc.repo, cookie)
    if user_session is not None:
        user = svc.repo.get_user(user_session.user_id)
        if user is not None:
            return Principal("user", "user_session", user_id=user.id, email=user.email)
    if not auth_required_for(settings, svc.repo):
        return Principal("admin", "open")
    return None


def current_principal(request: Request) -> Principal | None:
    if getattr(request.state, "principal_resolved", False):
        return getattr(request.state, "principal", None)
    principal = _resolve_principal(request)
    request.state.principal = principal
    request.state.principal_resolved = True
    return principal


def _check_cookie_origin(request: Request, principal: Principal) -> None:
    if principal.method in {"admin_session", "user_session"} and not same_origin(request):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "cross-origin account request rejected",
        )


def has_admin_access(request: Request) -> bool:
    """True for a signed-in administrator, token, or open local workspace."""
    principal = current_principal(request)
    return principal is not None and principal.role == "admin"


def require_authenticated(request: Request) -> Principal:
    """Allow admins, signed-in users, and open local deployments."""
    principal = current_principal(request)
    if principal is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "sign in to access this resource",
            headers={"WWW-Authenticate": "Bearer"},
        )
    _check_cookie_origin(request, principal)
    return principal


def require_admin(request: Request) -> Principal:
    """Protect every mutating route and any response that exposes internals."""
    principal = current_principal(request)
    if principal is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "administrator access required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if principal.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "administrator access required")
    _check_cookie_origin(request, principal)
    return principal


def _ownership_scope(principal: Principal) -> tuple[int | None, bool]:
    """Return ``(owner_id, all_owners)`` for a principal's data queries."""
    if principal.role == "user":
        return principal.user_id, False
    return None, True


async def read_upload(upload: UploadFile, limit_mb: int, label: str) -> bytes:
    """Read an upload up to the byte limit, never buffering an unbounded body."""
    limit = limit_mb * 1024 * 1024
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"{label} exceeds the {limit_mb} MB upload limit",
        )
    return data


def client_key(request: Request) -> str:
    """Best-effort client identity for rate limiting behind a managed proxy."""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()
    return request.client.host if request.client else "unknown"


# --------------------------------------------------------------------------- #
# authentication
# --------------------------------------------------------------------------- #
class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=512)
    email: str | None = Field(default=None, max_length=254)


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=512)


_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@lru_cache(maxsize=1)
def _dummy_password_hash() -> str:
    return hash_password(secrets.token_urlsafe(16))


def _normalize_email(value: str) -> str:
    email = value.strip().lower()
    if len(email) > 254 or not _EMAIL_PATTERN.match(email):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "enter a valid email address")
    return email


def _enforce_login_limit(request: Request) -> None:
    limiter = request.app.state.login_limiter
    key = client_key(request)
    if not limiter.allow(key):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many sign-in attempts; try again later",
            headers={"Retry-After": str(limiter.retry_after(key))},
        )


@router.get("/auth/status")
def auth_status(request: Request) -> dict[str, object]:
    """Tell the console which sign-in methods apply and who is signed in."""
    svc = services(request)
    settings = svc.settings
    required = auth_required_for(settings, svc.repo)
    if settings.admin_password is not None:
        method = "password"
    elif settings.api_key is not None:
        method = "token"
    elif not required:
        method = "none"
    else:
        method = "account"
    principal = current_principal(request)
    body: dict[str, object] = {
        "required": required,
        "authenticated": principal is not None,
        "method": method,
    }
    if principal is not None and principal.role == "user":
        body["role"] = "user"
        body["email"] = principal.email or ""
    return body


@router.post("/auth/login")
def auth_login(request: Request, response: Response, payload: LoginRequest) -> dict[str, object]:
    """Sign in an administrator (password) or a normal user (email + password)."""
    if not same_origin(request):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "cross-origin sign-in rejected")
    svc = services(request)
    settings = svc.settings
    _enforce_login_limit(request)
    repo = svc.repo

    if payload.email is not None:
        email = _normalize_email(payload.email)
        user = repo.get_user_by_email(email)
        encoded = user.password_hash if user is not None else _dummy_password_hash()
        valid = verify_password(payload.password, encoded)
        if user is None or not valid:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "incorrect email or password")
        previous = request.cookies.get(COOKIE_NAME)
        if previous:
            revoke_any_session(repo, previous)
        token, max_age = issue_user_session(settings, repo, user.id)
        set_session_cookie(settings, response, token, max_age)
        return {
            "authenticated": True,
            "role": "user",
            "email": user.email,
            "expires_in": max_age,
        }

    if settings.admin_password is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "password sign-in is not configured; use the administrator token or a user account",
        )
    if not password_matches(settings, payload.password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "incorrect administrator password")
    previous = request.cookies.get(COOKIE_NAME)
    if previous:
        revoke_any_session(repo, previous)
    token, max_age = issue_session(settings, repo)
    set_session_cookie(settings, response, token, max_age)
    return {"authenticated": True, "role": "admin", "expires_in": max_age}


@router.post("/auth/register", status_code=status.HTTP_201_CREATED)
def auth_register(
    request: Request, response: Response, payload: RegisterRequest
) -> dict[str, object]:
    """Create a normal user account and sign it in."""
    if not same_origin(request):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "cross-origin registration rejected")
    svc = services(request)
    settings = svc.settings
    if not settings.allow_registration:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "account registration is disabled")
    _enforce_login_limit(request)
    email = _normalize_email(payload.email)
    try:
        user = svc.repo.create_user(email, hash_password(payload.password))
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "email already registered") from exc
    previous = request.cookies.get(COOKIE_NAME)
    if previous:
        revoke_any_session(svc.repo, previous)
    token, max_age = issue_user_session(settings, svc.repo, user.id)
    set_session_cookie(settings, response, token, max_age)
    return {
        "authenticated": True,
        "role": "user",
        "email": user.email,
        "expires_in": max_age,
    }


@router.post("/auth/logout")
def auth_logout(request: Request, response: Response) -> dict[str, bool]:
    if not same_origin(request):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "cross-origin logout rejected")
    svc = services(request)
    revoke_any_session(svc.repo, request.cookies.get(COOKIE_NAME))
    clear_session_cookie(response, svc.settings)
    return {"authenticated": False}


@router.get("/auth/me", dependencies=[Depends(require_admin)])
def auth_me() -> dict[str, str]:
    """Confirm administrator access without exposing configuration."""
    return {"role": "admin"}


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

    payload: dict[str, object] = {
        "status": "ok",
        "version": __version__,
        "chunks": len(svc.store),
        "vision": yolo_available(),
        "auth_required": auth_required_for(svc.settings, svc.repo),
    }
    if not has_admin_access(request):
        return payload

    payload.update(
        {
            "env": svc.settings.env,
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
            "detector_model": Path(svc.settings.yolo_model).name,
            "langgraph": LANGGRAPH_AVAILABLE,
        }
    )
    return payload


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
    dependencies=[Depends(require_admin)],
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
            data = await read_upload(upload, svc.settings.max_upload_mb, upload.filename or "file")
            target = Path(tmp) / Path(upload.filename or "upload.md").name
            target.write_bytes(data)
            paths.append(target)
        try:
            result = ingest_files(paths, svc.store, svc.embedder, replace=replace)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    svc.retriever.invalidate()
    return result


@router.get("/policies", response_model=PolicyLibrary)
def policies(request: Request) -> PolicyLibrary:
    """The full readable policy corpus, grouped by document and clause."""
    return build_policy_library(services(request).store.records())


@router.post("/chat", response_model=ChatReply)
async def chat(request: Request, payload: ChatRequest) -> ChatReply:
    """Grounded safety-copilot reply, proxied through the server-side LLM.

    The browser never receives or sends provider credentials. The configured
    key stays in process settings; this route only accepts a question, bounded
    history, a compact snapshot of the current photo analysis, and an optional
    bounded thumbnail of the active photo for photo questions.
    """
    svc = services(request)
    limiter = request.app.state.chat_limiter
    key = client_key(request)
    if not limiter.allow(key):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many chat messages; try again later",
            headers={"Retry-After": str(limiter.retry_after(key))},
        )
    principal = current_principal(request)
    if principal is not None:
        _check_cookie_origin(request, principal)
    allow_llm = bool(svc.settings.chat_visitor_model or principal is not None)
    return await run_in_threadpool(
        svc.chat.answer,
        payload.message,
        history=payload.history,
        context=payload.context,
        allow_llm=allow_llm,
    )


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
    dependencies=[Depends(require_admin)],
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
    dependencies=[Depends(require_admin)],
)
def analyze_events(request: Request, events: list[SafetyEvent]) -> list[IncidentReport]:
    """Analyse pre-built events — used when the edge device owns event logic."""
    svc = services(request)
    reports = [svc.agent.analyze(event) for event in events]
    for event, report in zip(events, reports, strict=True):
        svc.repo.save_event(event)
        svc.repo.save_report(report)
    return reports


@router.post("/analyze/image")
async def analyze_image(
    request: Request,
    file: Annotated[UploadFile, File()],
    zones: Annotated[str | None, Form()] = None,
) -> dict[str, object]:
    """Public preview endpoint; only a signed-in administrator persists.

    Visitors can try the detector without signing in, but nothing they upload
    is written to the incident log. That keeps the demo useful without letting
    anonymous traffic mutate the record.
    """
    svc = services(request)
    limiter = request.app.state.analyze_limiter
    key = client_key(request)
    if not limiter.allow(key):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many image analyses; try again later",
            headers={"Retry-After": str(limiter.retry_after(key))},
        )

    principal = current_principal(request)
    if principal is not None:
        _check_cookie_origin(request, principal)

    payload = await read_upload(file, svc.settings.max_upload_mb, "image")
    if not yolo_available():
        raise HTTPException(
            status.HTTP_501_NOT_IMPLEMENTED,
            "ultralytics is not installed; install the vision extra "
            "or post observations to /analyze",
        )
    try:
        prepared = await run_in_threadpool(
            lambda: prepare_image(
                payload,
                max_pixels=svc.settings.max_image_pixels,
                min_side=svc.settings.min_image_side,
            )
        )
    except ImageInputError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc

    zone_map = load_zones_str(zones) if zones else {}

    def _detect() -> FrameObservations:
        detector = svc.get_detector()
        # Ultralytics predictors hold per-model state, so serialise inference
        # on the shared detector while keeping the rest of the request async.
        with svc.detector_lock:
            return detector.detect(
                prepared.data,
                camera_id="upload",
                frame_ref=file.filename or "upload",
                zones=zone_map,
            )

    try:
        observations = await run_in_threadpool(_detect)
    except DetectorError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc

    namespace = (
        f"user:{principal.user_id}" if principal is not None and principal.role == "user" else ""
    )

    def _assess() -> tuple[list[SafetyEvent], list[IncidentReport]]:
        events = generate_events(
            observations,
            ppe_iou_threshold=svc.settings.ppe_iou_threshold,
            namespace=namespace,
        )
        reports = [svc.agent.analyze(event) for event in events]
        return events, reports

    events, reports = await run_in_threadpool(_assess)

    saved = principal is not None
    owner_id = principal.user_id if principal is not None and principal.role == "user" else None
    if saved:

        def _persist() -> None:
            for event, report in zip(events, reports, strict=True):
                svc.repo.save_event(event, owner_id=owner_id)
                svc.repo.save_report(report)

        await run_in_threadpool(_persist)

    image_metadata = {
        "width": prepared.width,
        "height": prepared.height,
        "format": prepared.source_format,
        "original_bytes": prepared.source_bytes,
        "processed_bytes": len(prepared.data),
        "orientation_applied": prepared.exif_orientation_applied,
        "warnings": list(prepared.warnings),
    }
    return {
        "saved": saved,
        "frame": observ_repr(observations),
        "image": image_metadata,
        "warnings": list(prepared.warnings),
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
    principal: Annotated[Principal, Depends(require_authenticated)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    needs_review: bool | None = None,
) -> list[IncidentReport]:
    svc = services(request)
    owner_id, all_owners = _ownership_scope(principal)
    records = svc.store.records()
    return [
        hydrate_report_citations(report, records)
        for report in svc.repo.list_reports(
            limit=limit,
            needs_review=needs_review,
            owner_id=owner_id,
            all_owners=all_owners,
        )
    ]


@router.get("/reports/{event_id}")
def get_report(
    request: Request,
    principal: Annotated[Principal, Depends(require_authenticated)],
    event_id: Annotated[str, PathParam(min_length=1, max_length=64)],
) -> dict[str, object]:
    svc = services(request)
    repo = svc.repo
    owner_id, all_owners = _ownership_scope(principal)
    report = repo.get_report(event_id, owner_id=owner_id, all_owners=all_owners)
    if report is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "report not found")
    report = hydrate_report_citations(report, svc.store.records())
    return {
        "report": report,
        "reviews": repo.reviews_for(event_id, owner_id=owner_id, all_owners=all_owners),
    }


@router.post("/reports/{event_id}/review")
def review(
    request: Request,
    principal: Annotated[Principal, Depends(require_authenticated)],
    event_id: Annotated[str, PathParam(min_length=1, max_length=64)],
    decision: Literal["approved", "rejected", "escalated"],
    reviewer: str = Query(default="unknown", max_length=128),
    note: str = Query(default="", max_length=2000),
) -> dict[str, str]:
    repo = services(request).repo
    owner_id, all_owners = _ownership_scope(principal)
    if principal.role == "user" and principal.email:
        reviewer = principal.email
    if not repo.record_review(
        event_id,
        decision,
        reviewer=reviewer,
        note=note,
        owner_id=owner_id,
        all_owners=all_owners,
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "report not found")
    return {"event_id": event_id, "status": decision}


@router.get("/stats")
def stats(
    request: Request,
    principal: Annotated[Principal, Depends(require_authenticated)],
) -> dict[str, object]:
    owner_id, all_owners = _ownership_scope(principal)
    return services(request).repo.stats(owner_id=owner_id, all_owners=all_owners)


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
