"""Administrator authentication.

Two credentials are supported:

* a password, exchanged at ``POST /auth/login`` for a short-lived signed
  session cookie (the console's normal sign-in), and
* an optional bearer token for automation and health checks.

Both are verified server-side on every protected request. Nothing here trusts
the browser's UI state.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

from vigil.config import Settings

COOKIE_NAME = "vigil_admin"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _session_key(settings: Settings) -> bytes:
    """Signing key for session cookies.

    ``VIGIL_SESSION_SECRET`` is the explicit choice. Deriving from the admin
    password keeps local setups to a single variable and means changing the
    password revokes every existing session.
    """
    if settings.session_secret is not None:
        return settings.session_secret.get_secret_value().encode("utf-8")
    password = settings.admin_password.get_secret_value() if settings.admin_password else ""
    return hashlib.sha256(f"vigil-session:{password}".encode()).digest()


def password_matches(settings: Settings, candidate: str) -> bool:
    """Constant-time password check; hashing first hides the stored length."""
    if settings.admin_password is None:
        return False
    expected = settings.admin_password.get_secret_value().encode("utf-8")
    return hmac.compare_digest(
        hashlib.sha256(candidate.encode("utf-8")).digest(),
        hashlib.sha256(expected).digest(),
    )


def issue_session(settings: Settings) -> tuple[str, int]:
    """Return a signed cookie value and its lifetime in seconds."""
    max_age = settings.auth_session_hours * 3600
    payload = _b64encode(
        json.dumps(
            {"role": "admin", "exp": int(time.time()) + max_age},
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signature = hmac.new(_session_key(settings), payload.encode("ascii"), hashlib.sha256).digest()
    return f"{payload}.{_b64encode(signature)}", max_age


def session_valid(settings: Settings, value: str | None) -> bool:
    if not value or "." not in value:
        return False
    payload, signature = value.rsplit(".", 1)
    try:
        supplied = _b64decode(signature)
    except (ValueError, TypeError):
        return False
    expected = hmac.new(_session_key(settings), payload.encode("ascii"), hashlib.sha256).digest()
    if not hmac.compare_digest(supplied, expected):
        return False
    try:
        claims: dict[str, Any] = json.loads(_b64decode(payload))
    except (ValueError, TypeError):
        return False
    expires = claims.get("exp")
    return (
        claims.get("role") == "admin" and isinstance(expires, int) and expires >= int(time.time())
    )


def set_session_cookie(settings: Settings, response: Any, value: str, max_age: int) -> None:
    response.set_cookie(
        COOKIE_NAME,
        value,
        max_age=max_age,
        httponly=True,
        secure=settings.env == "prod",
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response: Any) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def same_origin(request: Any) -> bool:
    """Reject cross-site writes that ride on the session cookie.

    Bearer-token callers are exempt because a browser never attaches that
    header automatically. Requests without either header (curl, probes) are
    allowed; the cookie itself is the thing worth protecting.
    """
    if request.method in _SAFE_METHODS:
        return True
    if request.headers.get("sec-fetch-site") == "cross-site":
        return False
    origin = request.headers.get("origin")
    if not origin:
        return True
    host = request.headers.get("host", "")
    return origin.split("://", 1)[-1].rstrip("/") == host.rstrip("/")
