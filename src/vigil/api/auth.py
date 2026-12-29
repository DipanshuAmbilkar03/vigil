"""Authentication for administrators and normal user accounts.

Administrators sign in with ``VIGIL_ADMIN_PASSWORD`` (or present
``VIGIL_API_KEY`` for automation); normal users register/sign in with an email
and password. Both receive an opaque, server-side session:

* the browser receives a random 256-bit token in an HttpOnly cookie;
* the database stores only the token's SHA-256 hash, plus absolute expiry,
  idle tracking, and revocation (admin rows also carry a credential
  fingerprint so password/session-secret rotation invalidates them);
* logout revokes the row, so a copied cookie stops working immediately;
* user passwords are stored only as salted scrypt hashes.

Nothing here trusts browser UI state.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from functools import lru_cache
from typing import Any

from vigil.config import Settings
from vigil.db import Repository, UserSession

COOKIE_NAME = "vigil_admin"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_MAX_TOKEN_LENGTH = 512


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def password_matches(settings: Settings, candidate: str) -> bool:
    """Constant-time password check; hashing first hides the stored length."""
    if settings.admin_password is None:
        return False
    expected = settings.admin_password.get_secret_value().encode("utf-8")
    return hmac.compare_digest(
        hashlib.sha256(candidate.encode("utf-8")).digest(),
        hashlib.sha256(expected).digest(),
    )


# Small built-in deny-list of the most common passwords, rejected when a
# password is *set* (registration). Signing in with an existing password is
# never affected by this list.
COMMON_PASSWORDS = frozenset(
    {
        "password",
        "password1",
        "password123",
        "12345678",
        "123456789",
        "1234567890",
        "123123123",
        "1234567891",
        "qwerty123",
        "qwertyuiop",
        "11111111",
        "00000000",
        "abc12345",
        "abcd1234",
        "letmein123",
        "admin123",
        "iloveyou",
        "changeme",
        "welcome123",
        "football",
        "baseball",
        "dragon123",
        "monkey123",
        "sunshine",
        "master123",
        "shadow123",
        "superman",
        "trustno1",
    }
)


def password_is_common(password: str) -> bool:
    return password.strip().lower() in COMMON_PASSWORDS


#: Stored for OAuth-only accounts. Not a scrypt hash, so verify_password
#: always rejects it — password sign-in can never work for these accounts.
OAUTH_NO_PASSWORD_HASH = "oauth$no-password"


def hash_password(password: str) -> str:
    """Hash a user password with a fresh random salt and scrypt."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"


def verify_password(candidate: str, encoded: str) -> bool:
    """Constant-time verification of a stored scrypt password hash."""
    parts = encoded.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
    except ValueError:
        return False
    if n > 2**16 or r > 16 or p > 4 or n < 2**10 or r < 1 or p < 1:
        return False
    try:
        digest = hashlib.scrypt(
            candidate.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected)
        )
    except ValueError:
        return False
    return hmac.compare_digest(digest, expected)


@lru_cache(maxsize=8)
def _credential_fingerprint(password: str, session_secret: str) -> str:
    password_bytes = password.encode("utf-8")
    if session_secret:
        # With an explicit server secret, a database leak alone cannot test
        # guesses of the administrator password.
        return hmac.new(session_secret.encode("utf-8"), password_bytes, hashlib.sha256).hexdigest()
    # No explicit session secret: use an expensive salted verifier so password
    # rotation still invalidates sessions without making offline guesses cheap.
    return hashlib.scrypt(
        password_bytes or b"",
        salt=b"vigil-session-credential-v1",
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    ).hex()


def credential_fingerprint(settings: Settings) -> str:
    password = settings.admin_password.get_secret_value() if settings.admin_password else ""
    session_secret = settings.session_secret.get_secret_value() if settings.session_secret else ""
    return _credential_fingerprint(password, session_secret)


def issue_session(
    settings: Settings, repo: Repository, *, now: int | None = None
) -> tuple[str, int]:
    """Create a random server-side session and return (cookie token, max age)."""
    current = int(time.time()) if now is None else now
    max_age = settings.auth_session_hours * 3600
    token = secrets.token_urlsafe(32)
    repo.create_admin_session(
        token_hash=hash_session_token(token),
        credential_fingerprint=credential_fingerprint(settings),
        now=current,
        expires_at=current + max_age,
    )
    return token, max_age


def session_valid(
    settings: Settings,
    repo: Repository,
    value: str | None,
    *,
    now: int | None = None,
) -> bool:
    """Check a cookie token against the hashed, revocable session row."""
    if not value or len(value) > _MAX_TOKEN_LENGTH:
        return False
    session = repo.get_admin_session(hash_session_token(value))
    if session is None or session.revoked_at is not None:
        return False
    current = int(time.time()) if now is None else now
    if session.expires_at <= current:
        return False
    expected = credential_fingerprint(settings)
    if not hmac.compare_digest(session.credential_fingerprint, expected):
        return False
    idle_minutes = settings.auth_session_idle_minutes
    if idle_minutes and current - session.last_seen_at > idle_minutes * 60:
        return False
    repo.touch_admin_session(session.id, current)
    return True


def revoke_session(repo: Repository, value: str | None, *, now: int | None = None) -> None:
    """Revoke a session row by its cookie token; unknown tokens are a no-op."""
    if not value or len(value) > _MAX_TOKEN_LENGTH:
        return
    current = int(time.time()) if now is None else now
    repo.revoke_admin_session(hash_session_token(value), current)


def issue_user_session(
    settings: Settings, repo: Repository, user_id: int, *, now: int | None = None
) -> tuple[str, int]:
    """Create a normal-user server-side session and return (cookie token, max age)."""
    current = int(time.time()) if now is None else now
    max_age = settings.auth_session_hours * 3600
    token = secrets.token_urlsafe(32)
    repo.create_user_session(
        user_id=user_id,
        token_hash=hash_session_token(token),
        now=current,
        expires_at=current + max_age,
    )
    return token, max_age


def user_session_valid(
    settings: Settings,
    repo: Repository,
    value: str | None,
    *,
    now: int | None = None,
) -> UserSession | None:
    """Return the active user session for a cookie token, or None."""
    if not value or len(value) > _MAX_TOKEN_LENGTH:
        return None
    session = repo.get_user_session(hash_session_token(value))
    if session is None or session.revoked_at is not None:
        return None
    current = int(time.time()) if now is None else now
    if session.expires_at <= current:
        return None
    idle_minutes = settings.auth_session_idle_minutes
    if idle_minutes and current - session.last_seen_at > idle_minutes * 60:
        return None
    repo.touch_user_session(session.id, current)
    return session


def revoke_user_session(repo: Repository, value: str | None, *, now: int | None = None) -> None:
    """Revoke a normal-user session row by its cookie token."""
    if not value or len(value) > _MAX_TOKEN_LENGTH:
        return
    current = int(time.time()) if now is None else now
    repo.revoke_user_session(hash_session_token(value), current)


def revoke_any_session(repo: Repository, value: str | None, *, now: int | None = None) -> None:
    """Revoke a cookie token whether it belongs to an admin or user session."""
    if not value or len(value) > _MAX_TOKEN_LENGTH:
        return
    current = int(time.time()) if now is None else now
    token_hash = hash_session_token(value)
    repo.revoke_admin_session(token_hash, current)
    repo.revoke_user_session(token_hash, current)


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


def clear_session_cookie(response: Any, settings: Settings | None = None) -> None:
    response.delete_cookie(
        COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=bool(settings and settings.env == "prod"),
    )


def same_origin(request: Any) -> bool:
    """Reject cross-site writes that ride on the session cookie.

    Bearer-token callers are exempt at the route level because a browser never
    attaches that header automatically. Browser metadata is checked before
    falling back to Origin/Referer host matching.
    """
    if request.method in _SAFE_METHODS:
        return True
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site and fetch_site not in {"same-origin", "none"}:
        return False
    host = request.headers.get("host", "").rstrip("/").lower()
    origin = request.headers.get("origin")
    if origin:
        return origin.split("://", 1)[-1].rstrip("/").lower() == host
    referer = request.headers.get("referer")
    if referer:
        referer_host = referer.split("://", 1)[-1].split("/", 1)[0].rstrip("/").lower()
        return referer_host == host
    return True
