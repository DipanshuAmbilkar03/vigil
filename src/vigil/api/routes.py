"""HTTP surface.

The important route is `POST /analyze`: it takes a *recorded observation*
payload rather than an image. That is what makes the reasoning system testable
and demoable without a GPU, and it is also how a real deployment integrates —
the edge box runs YOLO and ships structured observations.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import secrets
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, cast
from urllib.parse import urlencode

import httpx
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
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from vigil.api.auth import (
    COOKIE_NAME,
    OAUTH_NO_PASSWORD_HASH,
    clear_session_cookie,
    hash_password,
    issue_session,
    issue_user_session,
    password_is_common,
    password_matches,
    revoke_any_session,
    same_origin,
    session_valid,
    set_session_cookie,
    user_session_valid,
    verify_password,
)
from vigil.api.deps import Services
from vigil.api.limits import DbSlidingWindowLimiter
from vigil.config import Settings
from vigil.db import Repository
from vigil.policy_library import build_policy_library, hydrate_report_citations
from vigil.schemas import (
    ChatReply,
    ChatRequest,
    ChatTurn,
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
logger = logging.getLogger(__name__)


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
    """Best-effort client identity for rate limiting behind a managed proxy.

    Behind Modal's proxy the real client address is appended to
    ``X-Forwarded-For`` by the platform, so the *last* hop is the one the
    proxy actually observed; earlier entries are client-supplied and easy
    to spoof. Fall back to ``X-Real-IP`` and then the socket peer.
    """
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        if hops:
            return hops[-1][:128]
    real_ip = request.headers.get("x-real-ip", "").strip()
    if real_ip:
        return real_ip[:128]
    return request.client.host if request.client else "unknown"


def _rate_limiter(
    request: Request, bucket: str, limit: int, window_seconds: int
) -> DbSlidingWindowLimiter:
    """Lazily build (and cache) the DB-backed limiter for a bucket."""
    cache = getattr(request.app.state, "rate_limiters", None)
    if cache is None:
        cache = {}
        request.app.state.rate_limiters = cache
    limiter = cache.get(bucket)
    if limiter is None or limiter.limit != limit or limiter.window_seconds != window_seconds:
        limiter = DbSlidingWindowLimiter(
            services(request).repo,
            bucket=bucket,
            limit=limit,
            window_seconds=window_seconds,
        )
        cache[bucket] = limiter
    return limiter


def _enforce_rate_limit(
    request: Request,
    bucket: str,
    limit: int,
    window_seconds: int,
    key: str,
    message: str,
) -> DbSlidingWindowLimiter:
    limiter = _rate_limiter(request, bucket, limit, window_seconds)
    if not limiter.allow(key):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            message,
            headers={"Retry-After": str(limiter.retry_after(key))},
        )
    return limiter


def _actor_label(request: Request, principal: Principal | None) -> str:
    if principal is not None and principal.role == "user":
        return principal.email or "user"
    if principal is not None:
        return "admin"
    # Anonymous/denied attempts: correlate by hashed IP, never store raw IPs.
    digest = hashlib.sha256(client_key(request).encode()).hexdigest()[:8]
    return f"anonymous-{digest}"


def _record_activity(
    request: Request,
    *,
    kind: str,
    detail: str = "",
    principal: Principal | None = None,
    user_id: int | None = None,
    label: str | None = None,
) -> None:
    """Best-effort audit write for the admin monitoring view."""
    try:
        resolved = principal if principal is not None else current_principal(request)
        actor_user_id = user_id
        if actor_user_id is None and resolved is not None and resolved.role == "user":
            actor_user_id = resolved.user_id
        services(request).repo.record_activity(
            actor_user_id=actor_user_id,
            actor_label=label or _actor_label(request, resolved),
            kind=kind,
            detail=detail,
        )
    except Exception:  # audit must never break the request it records
        logger.warning("activity recording failed for kind=%s", kind, exc_info=True)


def _report_payload(report: IncidentReport, principal: Principal | None) -> dict[str, object]:
    """Serialize a report, stripping model/trace internals for non-admins.

    The console only needs ``trace.issues`` (verification notes); step
    timings, model name, latency and attempt counts stay admin-only. All
    citations are already path-sanitized by the schema validators.
    """
    payload: dict[str, object] = report.model_dump(mode="json")
    if principal is not None and principal.role == "admin":
        return payload
    trace = payload.get("trace") if isinstance(payload.get("trace"), dict) else {}
    payload["trace"] = {"issues": trace.get("issues", []) if isinstance(trace, dict) else []}
    payload.pop("model", None)
    payload.pop("latency_ms", None)
    payload.pop("attempts", None)
    return payload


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


def _login_keys(request: Request, identifier: str) -> list[str]:
    """Failed-login buckets: per IP, and per IP+identity (email/admin)."""
    ip = client_key(request)
    return [f"ip:{ip}", f"ip:{ip}|id:{identifier}"]


def _enforce_failed_login_limit(request: Request, identifier: str) -> DbSlidingWindowLimiter:
    """429 when too many *failed* attempts; successes never count."""
    svc = services(request)
    limiter = _rate_limiter(
        request,
        "login_fail",
        svc.settings.login_rate_limit,
        svc.settings.login_rate_window_seconds,
    )
    for key in _login_keys(request, identifier):
        if not limiter.peek(key):
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "too many sign-in attempts; try again later",
                headers={"Retry-After": str(limiter.retry_after(key))},
            )
    return limiter


def _record_failed_login(
    request: Request, limiter: DbSlidingWindowLimiter, identifier: str
) -> None:
    for key in _login_keys(request, identifier):
        limiter.record(key)


def _clear_failed_login(request: Request, limiter: DbSlidingWindowLimiter, identifier: str) -> None:
    # Clear only this identity's failures; the IP-wide bucket decays naturally.
    ip = client_key(request)
    limiter.clear(f"ip:{ip}|id:{identifier}")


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
        "google": _google_enabled(settings),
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
    repo = svc.repo

    if payload.email is not None:
        email = _normalize_email(payload.email)
        limiter = _enforce_failed_login_limit(request, email)
        user = repo.get_user_by_email(email)
        encoded = user.password_hash if user is not None else _dummy_password_hash()
        valid = verify_password(payload.password, encoded)
        if user is None or not valid:
            _record_failed_login(request, limiter, email)
            _record_activity(
                request,
                kind="login_failed",
                detail=f"failed sign-in for {email}",
                user_id=user.id if user is not None else None,
                label=email,
            )
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "incorrect email or password")
        _clear_failed_login(request, limiter, email)
        _record_activity(
            request,
            kind="login",
            detail="signed in",
            user_id=user.id,
            label=user.email,
        )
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
    limiter = _enforce_failed_login_limit(request, "admin")
    if not password_matches(settings, payload.password):
        _record_failed_login(request, limiter, "admin")
        _record_activity(
            request,
            kind="login_failed",
            detail="failed administrator sign-in",
            label="admin",
        )
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "incorrect administrator password")
    _clear_failed_login(request, limiter, "admin")
    _record_activity(request, kind="login", detail="administrator signed in", label="admin")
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
    _enforce_rate_limit(
        request,
        "register",
        settings.register_rate_limit,
        settings.register_rate_window_seconds,
        f"ip:{client_key(request)}",
        "too many registration attempts; try again later",
    )
    if password_is_common(payload.password):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "choose a less common password",
        )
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
    _record_activity(
        request,
        kind="register",
        detail="created account",
        user_id=user.id,
        label=user.email,
    )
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
    principal = current_principal(request)
    _record_activity(request, kind="logout", detail="signed out", principal=principal)
    revoke_any_session(svc.repo, request.cookies.get(COOKIE_NAME))
    clear_session_cookie(response, svc.settings)
    return {"authenticated": False}


@router.get("/auth/me", dependencies=[Depends(require_admin)])
def auth_me() -> dict[str, str]:
    """Confirm administrator access without exposing configuration."""
    return {"role": "admin"}


# --------------------------------------------------------------------------- #
# Google OAuth (optional; enabled by VIGIL_GOOGLE_CLIENT_ID/SECRET)
# --------------------------------------------------------------------------- #
_GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
# Token introspection on the same host as the token endpoint. (The classic
# openid.net/connect userinfo URL returns 404 from Google today, and
# www.googleapis.com can be unreachable/slow from some networks; tokeninfo
# returns the same sub/email/email_verified claims for a fresh token.)
_GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
_OAUTH_STATE_COOKIE = "vigil_oauth_state"
_OAUTH_VERIFIER_COOKIE = "vigil_oauth_verifier"


def _google_enabled(settings: Settings) -> bool:
    return bool(settings.google_client_id and settings.google_client_secret)


def _google_redirect_uri(request: Request, settings: Settings) -> str:
    if settings.google_redirect_uri:
        return settings.google_redirect_uri
    return str(request.url_for("auth_google_callback"))


def _oauth_error_redirect() -> RedirectResponse:
    response = RedirectResponse("/app/?auth_error=google#analyze", status_code=302)
    for name in (_OAUTH_STATE_COOKIE, _OAUTH_VERIFIER_COOKIE):
        response.delete_cookie(name, path="/auth/google")
    return response


@router.get("/auth/google/login", name="auth_google_login")
def google_login(request: Request) -> RedirectResponse:
    """Start Google sign-in (authorization code + PKCE + CSRF state)."""
    svc = services(request)
    settings = svc.settings
    if not _google_enabled(settings):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "google sign-in is not configured")
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    query = urlencode(
        {
            "client_id": settings.google_client_id or "",
            "redirect_uri": _google_redirect_uri(request, settings),
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
            "access_type": "online",
        }
    )
    response = RedirectResponse(f"{_GOOGLE_AUTH_URL}?{query}", status_code=302)
    for name, value in ((_OAUTH_STATE_COOKIE, state), (_OAUTH_VERIFIER_COOKIE, verifier)):
        response.set_cookie(
            name,
            value,
            max_age=600,
            httponly=True,
            secure=settings.env == "prod",
            samesite="lax",
            path="/auth/google",
        )
    return response


@router.get("/auth/google/callback", name="auth_google_callback")
def google_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Exchange the Google code, find/link/create the account, sign in."""
    svc = services(request)
    settings = svc.settings
    if not _google_enabled(settings) or error or not code:
        return _oauth_error_redirect()
    expected_state = request.cookies.get(_OAUTH_STATE_COOKIE, "")
    verifier = request.cookies.get(_OAUTH_VERIFIER_COOKIE, "")
    if not expected_state or not state or not secrets.compare_digest(state, expected_state):
        return _oauth_error_redirect()
    if not verifier:
        return _oauth_error_redirect()
    try:
        token_response = httpx.post(
            _GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.google_client_id or "",
                "client_secret": (
                    settings.google_client_secret.get_secret_value()
                    if settings.google_client_secret
                    else ""
                ),
                "redirect_uri": _google_redirect_uri(request, settings),
                "grant_type": "authorization_code",
                "code_verifier": verifier,
            },
            timeout=15,
        )
        token_response.raise_for_status()
        access_token = token_response.json().get("access_token")
        if not access_token:
            return _oauth_error_redirect()
        userinfo_response = httpx.get(
            _GOOGLE_TOKENINFO_URL,
            params={"access_token": access_token},
            timeout=15,
        )
        userinfo_response.raise_for_status()
        info = userinfo_response.json()
    except Exception as exc:
        detail = type(exc).__name__
        if isinstance(exc, httpx.HTTPStatusError):
            body = (exc.response.text or "")[:200]
            detail = f"{type(exc).__name__} status={exc.response.status_code} body={body!r}"
        logger.warning("google oauth exchange failed: %s", detail)
        return _oauth_error_redirect()

    # Tokeninfo echoes the audience; it must be our own client.
    if info.get("aud") and info.get("aud") != settings.google_client_id:
        return _oauth_error_redirect()
    sub = str(info.get("sub") or "")
    email_raw = str(info.get("email") or "")
    verified = info.get("email_verified") is True or info.get("email_verified") == "true"
    if not sub or not email_raw or not verified:
        return _oauth_error_redirect()
    try:
        email = _normalize_email(email_raw)
    except HTTPException:
        return _oauth_error_redirect()

    repo = svc.repo
    user = repo.get_user_by_google_sub(sub)
    if user is None:
        existing = repo.get_user_by_email(email)
        if existing is not None:
            repo.link_google_sub(existing.id, sub)
            user = repo.get_user(existing.id)
        else:
            user = repo.create_user(email, OAUTH_NO_PASSWORD_HASH, google_sub=sub)
    if user is None:  # pragma: no cover - defensive
        return _oauth_error_redirect()

    previous = request.cookies.get(COOKIE_NAME)
    if previous:
        revoke_any_session(repo, previous)
    token, max_age = issue_user_session(settings, repo, user.id)
    response = RedirectResponse("/app/#analyze", status_code=302)
    set_session_cookie(settings, response, token, max_age)
    for name in (_OAUTH_STATE_COOKIE, _OAUTH_VERIFIER_COOKIE):
        response.delete_cookie(name, path="/auth/google")
    _record_activity(
        request,
        kind="login",
        detail="signed in with Google",
        user_id=user.id,
        label=user.email,
    )
    return response


# --------------------------------------------------------------------------- #
# health
# --------------------------------------------------------------------------- #
@router.get("/health")
def health() -> dict[str, str]:
    """Liveness probe. Deliberately minimal: no version, backend, path or
    configuration details leave the server on this unauthenticated route."""
    return {"status": "ok"}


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
    _enforce_rate_limit(
        request,
        "ingest",
        svc.settings.ingest_rate_limit,
        svc.settings.ingest_rate_window_seconds,
        f"ip:{client_key(request)}",
        "too many ingest requests; try again later",
    )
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
            # Generic message: ingest errors can embed absolute server paths.
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "could not ingest the supplied policy files"
            ) from exc
    svc.retriever.invalidate()
    _record_activity(
        request,
        kind="ingest",
        detail=f"ingested {result.files} files · {result.chunks} clauses"
        + (" (replaced corpus)" if replace else ""),
        label="admin",
    )
    return result


@router.get("/policies", response_model=PolicyLibrary)
def policies(request: Request) -> PolicyLibrary:
    """The full readable policy corpus, grouped by document and clause."""
    return build_policy_library(services(request).store.records())


def _require_chat_principal(request: Request) -> Principal | None:
    principal = current_principal(request)
    if principal is not None:
        _check_cookie_origin(request, principal)
        return principal
    if not services(request).settings.allow_anonymous_chat:
        # Chat is an operation, not read-only browsing: in authenticated
        # deployments a visitor must sign in first (the console opens its
        # sign-in dialog on 401). The open local workspace still works.
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "sign in to use policy chat",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return None


@router.post("/chat", response_model=ChatReply)
async def chat(request: Request, payload: ChatRequest) -> ChatReply:
    """Grounded safety-copilot reply, proxied through the server-side LLM.

    The browser never receives or sends provider credentials. The configured
    key stays in process settings; this route only accepts a question, bounded
    history, a compact snapshot of the current photo analysis, and an optional
    bounded thumbnail of the active photo for photo questions.
    """
    svc = services(request)
    principal = _require_chat_principal(request)
    _enforce_rate_limit(
        request,
        "chat",
        svc.settings.chat_rate_limit,
        svc.settings.chat_rate_window_seconds,
        f"ip:{client_key(request)}",
        "too many chat messages; try again later",
    )
    # Daily spend cap per account (per IP for opted-in anonymous chat);
    # administrators and the open local workspace are exempt.
    user_id = principal.user_id if principal is not None and principal.role == "user" else None
    if principal is None or user_id is not None:
        _enforce_rate_limit(
            request,
            "chat_day",
            svc.settings.chat_daily_limit_per_user,
            86_400,
            f"user:{user_id}" if user_id is not None else f"ip:{client_key(request)}",
            "daily chat limit reached; try again tomorrow",
        )
    # Server-side memory for signed-in users: stored turns take precedence
    # over what the browser sends, so memory survives reloads/devices.
    history = payload.history
    if user_id is not None:
        stored = await run_in_threadpool(svc.repo.chat_history, user_id, limit=8)
        if stored:
            history = [
                ChatTurn(
                    role=cast(Literal["user", "assistant"], turn["role"]), content=turn["content"]
                )
                for turn in stored
            ]
    allow_llm = bool(svc.settings.chat_visitor_model or principal is not None)
    reply = await run_in_threadpool(
        svc.chat.answer,
        payload.message,
        history=history,
        context=payload.context,
        allow_llm=allow_llm,
    )
    if user_id is not None:
        await run_in_threadpool(
            svc.repo.append_chat_turns,
            user_id,
            [("user", payload.message), ("assistant", reply.answer)],
        )
    _record_activity(
        request,
        kind="chat",
        detail=(
            f"chat · {len(payload.message)} chars · {reply.mode}"
            + (" · grounded" if reply.grounded else "")
        ),
        principal=principal,
    )
    # Model names are an internal detail; the local responder label is not.
    if reply.mode == "model" and not (principal is not None and principal.role == "admin"):
        reply = reply.model_copy(update={"model": ""})
    return reply


@router.post("/chat/reset")
async def chat_reset(request: Request) -> dict[str, bool]:
    """Forget the signed-in user's stored chat memory (console Reset chat)."""
    svc = services(request)
    principal = _require_chat_principal(request)
    if principal is not None and principal.role == "user" and principal.user_id is not None:
        await run_in_threadpool(svc.repo.clear_chat_history, principal.user_id)
    return {"cleared": True}


@router.get("/search", response_model=SearchHit)
def search(
    request: Request,
    q: Annotated[str, Query(min_length=2, max_length=500)],
    k: Annotated[int, Query(ge=1, le=20)] = 5,
) -> SearchHit:
    svc = services(request)
    _enforce_rate_limit(
        request,
        "search",
        svc.settings.search_rate_limit,
        svc.settings.search_rate_window_seconds,
        f"ip:{client_key(request)}",
        "too many search requests; try again later",
    )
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
    """Image analysis endpoint.

    Detection + LLM assessment is the deployment's expensive surface, so in
    authenticated deployments it requires a signed-in principal (anonymous
    callers get 401 and the console opens its sign-in dialog). The open
    local workspace (no credentials/accounts) still works. Operators may
    restore anonymous previews with ``VIGIL_ALLOW_ANONYMOUS_ANALYZE=true``;
    those are bounded by the per-IP quota below and a 10 MB upload cap, and
    are never persisted.
    """
    svc = services(request)
    settings = svc.settings

    principal = current_principal(request)
    if principal is not None:
        _check_cookie_origin(request, principal)
    elif not settings.allow_anonymous_analyze:
        _record_activity(
            request,
            kind="analyze_denied",
            detail=f"anonymous analysis attempt ({file.filename or 'upload'})",
            label=_actor_label(request, None),
        )
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "sign in to analyze images",
            headers={"WWW-Authenticate": "Bearer"},
        )

    is_admin = principal is not None and principal.role == "admin"
    rate_key = (
        f"user:{principal.user_id}"
        if principal is not None and principal.role == "user"
        else f"ip:{client_key(request)}"
    )
    _enforce_rate_limit(
        request,
        "analyze",
        settings.analyze_rate_limit_admin if is_admin else settings.analyze_rate_limit,
        settings.analyze_rate_window_seconds,
        rate_key,
        "too many image analyses; try again later",
    )

    # Per-user saved-report quota, checked before any expensive work.
    quota = settings.report_quota_per_user
    owner_id = principal.user_id if principal is not None and principal.role == "user" else None
    if (
        owner_id is not None
        and quota > 0
        and svc.repo.count_reports(owner_id=owner_id, all_owners=False) >= quota
    ):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "saved report quota exceeded for this account",
        )

    upload_limit_mb = settings.max_upload_mb
    if principal is None:
        upload_limit_mb = min(upload_limit_mb, settings.anonymous_max_upload_mb)
    payload = await read_upload(file, upload_limit_mb, "image")
    if not yolo_available():
        raise HTTPException(
            status.HTTP_501_NOT_IMPLEMENTED,
            "ultralytics is not installed; install the vision extra "
            "or post observations to /analyze",
        )
    timeout = settings.analyze_timeout_seconds
    try:
        prepared = await asyncio.wait_for(
            run_in_threadpool(
                lambda: prepare_image(
                    payload,
                    max_pixels=settings.max_image_pixels,
                    min_side=settings.min_image_side,
                )
            ),
            timeout=timeout,
        )
    except TimeoutError:
        raise HTTPException(
            status.HTTP_504_GATEWAY_TIMEOUT, "image preparation timed out"
        ) from None
    except ImageInputError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc

    zone_map = load_zones_str(zones) if zones else {}
    frame_ref = Path((file.filename or "upload").replace("\\", "/")).name or "upload"

    def _detect() -> FrameObservations:
        detector = svc.get_detector()
        # Ultralytics predictors hold per-model state, so serialise inference
        # on the shared detector while keeping the rest of the request async.
        with svc.detector_lock:
            return detector.detect(
                prepared.data,
                camera_id="upload",
                frame_ref=frame_ref,
                zones=zone_map,
            )

    try:
        observations = await asyncio.wait_for(run_in_threadpool(_detect), timeout=timeout)
    except TimeoutError:
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "image analysis timed out") from None
    except DetectorError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc

    namespace = (
        f"user:{principal.user_id}" if principal is not None and principal.role == "user" else ""
    )

    def _make_events() -> list[SafetyEvent]:
        return generate_events(
            observations,
            ppe_iou_threshold=svc.settings.ppe_iou_threshold,
            namespace=namespace,
        )

    try:
        events = await asyncio.wait_for(run_in_threadpool(_make_events), timeout=timeout)
    except TimeoutError:
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "image analysis timed out") from None

    # Assess events concurrently: reasoning providers can take tens of
    # seconds per event, so a single timeout for the whole batch (previous
    # behavior) reliably 504'd multi-violation photos. The timeout now
    # applies per event, and events run in parallel in the threadpool.
    async def _assess_one(event: SafetyEvent) -> IncidentReport:
        return await asyncio.wait_for(run_in_threadpool(svc.agent.analyze, event), timeout=timeout)

    try:
        reports = list(await asyncio.gather(*(_assess_one(event) for event in events)))
    except TimeoutError:
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "image analysis timed out") from None

    saved = principal is not None
    if saved and owner_id is not None and quota > 0:
        current = svc.repo.count_reports(owner_id=owner_id, all_owners=False)
        if current + len(reports) > quota:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "saved report quota exceeded for this account",
            )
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
    _record_activity(
        request,
        kind="analyze",
        detail=(
            f"analyzed {frame_ref} — {len(reports)} findings"
            + (", saved" if saved else ", preview (not saved)")
        ),
        principal=principal,
    )
    return {
        "saved": saved,
        "frame": observ_repr(observations),
        "image": image_metadata,
        "warnings": list(prepared.warnings),
        "detections": [detection.model_dump() for detection in observations.detections],
        "events": [event.model_dump() for event in events],
        "reports": [_report_payload(report, principal) for report in reports],
    }


# --------------------------------------------------------------------------- #
# reports & review
# --------------------------------------------------------------------------- #
@router.get("/reports")
def list_reports(
    request: Request,
    principal: Annotated[Principal, Depends(require_authenticated)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    needs_review: bool | None = None,
) -> list[dict[str, object]]:
    svc = services(request)
    owner_id, all_owners = _ownership_scope(principal)
    records = svc.store.records()
    return [
        _report_payload(hydrate_report_citations(report, records), principal)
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
        "report": _report_payload(report, principal),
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
    _record_activity(
        request,
        kind="review",
        detail=f"{decision} report {event_id[:12]}",
        principal=principal,
    )
    return {"event_id": event_id, "status": decision}


@router.get("/stats")
def stats(
    request: Request,
    principal: Annotated[Principal, Depends(require_authenticated)],
) -> dict[str, object]:
    owner_id, all_owners = _ownership_scope(principal)
    return services(request).repo.stats(owner_id=owner_id, all_owners=all_owners)


# --------------------------------------------------------------------------- #
# admin monitoring (administrators only)
# --------------------------------------------------------------------------- #
@router.get("/admin/users", dependencies=[Depends(require_admin)])
def admin_users(request: Request) -> dict[str, object]:
    """Every account with usage counters, for the monitoring view."""
    return {"users": services(request).repo.admin_user_summaries()}


@router.get("/admin/activity", dependencies=[Depends(require_admin)])
def admin_activity(
    request: Request,
    user_id: int | None = None,
    kind: str | None = Query(default=None, max_length=32),
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> dict[str, object]:
    """Latest monitored actions across (or for one) account(s)."""
    return {
        "activity": services(request).repo.list_activity(user_id=user_id, kind=kind, limit=limit)
    }


@router.get("/admin/users/{user_id}", dependencies=[Depends(require_admin)])
def admin_user_detail(
    request: Request,
    principal: Annotated[Principal, Depends(require_admin)],
    user_id: int,
) -> dict[str, object]:
    """One user's monitoring detail: summary, activity, reports, chats."""
    svc = services(request)
    summary = next((row for row in svc.repo.admin_user_summaries() if row["id"] == user_id), None)
    if summary is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "user not found")
    reports = svc.repo.list_reports(owner_id=user_id, all_owners=False, limit=20)
    return {
        "user": summary,
        "activity": svc.repo.list_activity(user_id=user_id, limit=50),
        "reports": [_report_payload(report, principal) for report in reports],
        "chats": svc.repo.admin_user_chats(user_id, limit=50),
    }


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
