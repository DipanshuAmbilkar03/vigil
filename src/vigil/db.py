"""Persistence for events, reports, human reviews, users and sessions.

SQLAlchemy 2.0 with a JSON payload alongside typed columns: the typed columns
serve the dashboard queries, the payload is the exact Pydantic document the API
returns. That means the audit record is byte-for-byte what the model produced,
which matters when a report is contested.

Security boundaries owned here:

* connection handling: SQLite files are created ``0600`` with foreign keys,
  ``secure_delete`` and a busy timeout enabled; PostgreSQL TLS mode is applied
  from settings;
* admin sessions: only a SHA-256 hash of the random cookie token is stored,
  alongside absolute expiry, idle tracking, revocation and a credential
  fingerprint so password/session-secret rotation invalidates sessions;
* user accounts and isolation: passwords are stored only as salted scrypt
  hashes, user sessions store only token hashes, and events carry an optional
  ``owner_id`` so normal-user reads can be scoped to their owner.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    and_,
    create_engine,
    delete,
    event,
    func,
    inspect,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from vigil.schemas import IncidentReport, SafetyEvent

if TYPE_CHECKING:
    from vigil.config import Settings


class Base(DeclarativeBase):
    pass


class EventRow(Base):
    __tablename__ = "events"

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    hazard: Mapped[str] = mapped_column(String(64), index=True)
    camera_id: Mapped[str] = mapped_column(String(64))
    frame_ref: Mapped[str] = mapped_column(String(256))
    zone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confidence: Mapped[float] = mapped_column(Float)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    # NULL belongs to the deployment/admin workspace (legacy rows too); a
    # normal user's analyses carry their users.id and are only visible to them.
    owner_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class ReportRow(Base):
    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(
        ForeignKey("events.event_id", ondelete="CASCADE"), unique=True, index=True
    )
    severity: Mapped[str] = mapped_column(String(16), index=True)
    grounded: Mapped[bool] = mapped_column(Boolean, default=False)
    needs_human_review: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    model: Mapped[str] = mapped_column(String(64), default="unknown")
    citations: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class ReviewRow(Base):
    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(
        ForeignKey("events.event_id", ondelete="CASCADE"), index=True
    )
    decision: Mapped[str] = mapped_column(String(32))
    reviewer: Mapped[str] = mapped_column(String(128), default="unknown")
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class AdminSessionRow(Base):
    """One server-side administrator session.

    The cookie holds a random 256-bit token; only its SHA-256 hash is persisted,
    so a leaked database read cannot be replayed as a browser session. Epoch
    seconds avoid SQLite/PostgreSQL timezone ambiguity when comparing times.
    """

    __tablename__ = "admin_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    credential_fingerprint: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[int] = mapped_column(Integer)
    last_seen_at: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(Integer, index=True)
    revoked_at: Mapped[int | None] = mapped_column(Integer, nullable=True)


@dataclass(frozen=True)
class AdminSession:
    id: int
    token_hash: str
    credential_fingerprint: str
    expires_at: int
    last_seen_at: int
    revoked_at: int | None


class UserRow(Base):
    """A normal user account. Only a salted scrypt hash of the password is kept."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    # OAuth-only accounts store an unusable sentinel here (never verifiable).
    password_hash: Mapped[str] = mapped_column(Text)
    google_sub: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


@dataclass(frozen=True)
class User:
    id: int
    email: str
    password_hash: str
    google_sub: str | None = None


class UserSessionRow(Base):
    """One server-side normal-user session; only the token hash is persisted."""

    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[int] = mapped_column(Integer)
    last_seen_at: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(Integer, index=True)
    revoked_at: Mapped[int | None] = mapped_column(Integer, nullable=True)


@dataclass(frozen=True)
class UserSession:
    id: int
    user_id: int
    token_hash: str
    expires_at: int
    last_seen_at: int
    revoked_at: int | None


class ChatTurnRow(Base):
    """One stored chat turn for server-side per-user conversation memory.

    Only signed-in normal users get memory; rows cascade away with the user.
    Keep the newest 50 turns per user (enforced on append).
    """

    __tablename__ = "chat_turns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class ActivityEventRow(Base):
    """One monitored action for the admin-only monitoring view.

    Written by the routes for sign-ins (success and failure), registrations,
    photo analyses, chats, reviews and ingests. ``actor_user_id`` is set for
    normal-user actions; administrators use the ``admin`` label and denied
    anonymous attempts carry a hashed-IP label (never a raw address).
    """

    __tablename__ = "activity_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    actor_label: Mapped[str] = mapped_column(String(254), default="")
    kind: Mapped[str] = mapped_column(String(32), index=True)
    detail: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )


class RateLimitHitRow(Base):
    """One rate-limit hit in the shared (DB-backed) sliding-window store.

    The deployed app database (SQLite on the Modal volume, or PostgreSQL) is
    the counter store, so limits hold across containers/restarts instead of
    resetting per process like the old in-memory limiter. Only a hash of the
    client key is stored — never a raw IP or user identifier.
    """

    __tablename__ = "rate_limit_hits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bucket: Mapped[str] = mapped_column(String(64), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), index=True)
    hit_at: Mapped[int] = mapped_column(Integer, index=True)


def effective_database_url(settings: Settings) -> str:
    """Return the connection URL with explicit PostgreSQL TLS settings applied."""
    url = make_url(settings.database_url)
    if url.get_backend_name() in {"postgresql", "postgres"}:
        query: dict[str, str] = {}
        if settings.database_ssl_mode:
            query["sslmode"] = settings.database_ssl_mode
        if settings.database_ssl_root_cert:
            query["sslrootcert"] = settings.database_ssl_root_cert
        if query:
            url = url.update_query_dict(query)
    return url.render_as_string(hide_password=False)


def _sqlite_file_path(url: str) -> Path | None:
    parsed = make_url(url)
    if parsed.get_backend_name() != "sqlite":
        return None
    database = parsed.database or ""
    if not database or database == ":memory:" or database.startswith("file:"):
        return None
    return Path(database).expanduser()


def _secure_sqlite_files(url: str, *, create: bool) -> None:
    path = _sqlite_file_path(url)
    if path is None:
        return
    if create:
        if path.parent and not path.parent.exists():
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Create before SQLite does, then tighten an existing 0644 database.
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        os.chmod(path, 0o600)
    elif path.exists():
        os.chmod(path, 0o600)
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{path}{suffix}")
        if sidecar.exists():
            with contextlib.suppress(OSError):
                os.chmod(sidecar, 0o600)


def _configure_sqlite(dbapi_connection: Any, _connection_record: Any) -> None:
    """Enforce relational integrity and wipe deleted pages on every connection."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA secure_delete=ON")
    finally:
        cursor.close()


def make_engine(settings: Settings | str) -> Engine:
    """Build a hardened SQLAlchemy engine for the configured database."""
    url = settings if isinstance(settings, str) else effective_database_url(settings)
    backend = make_url(url).get_backend_name()
    kwargs: dict[str, Any] = {"pool_pre_ping": True, "future": True}
    if backend == "sqlite":
        _secure_sqlite_files(url, create=True)
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(url, **kwargs)
    if backend == "sqlite":
        event.listen(engine, "connect", _configure_sqlite)
    return engine


def _ensure_event_ownership_column(engine: Engine) -> None:
    """Add ``events.owner_id`` to databases created before per-user isolation."""
    columns = {column["name"] for column in inspect(engine).get_columns("events")}
    if "owner_id" in columns:
        return
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE events ADD COLUMN owner_id INTEGER"))
        connection.execute(
            text("CREATE INDEX IF NOT EXISTS ix_events_owner_id ON events (owner_id)")
        )


def _ensure_user_oauth_column(engine: Engine) -> None:
    """Add ``users.google_sub`` to databases created before Google sign-in."""
    columns = {column["name"] for column in inspect(engine).get_columns("users")}
    if "google_sub" in columns:
        return
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE users ADD COLUMN google_sub VARCHAR(128)"))
        connection.execute(
            text("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_google_sub ON users (google_sub)")
        )


def init_db(engine: Engine) -> None:
    Base.metadata.create_all(engine)
    _ensure_event_ownership_column(engine)
    _ensure_user_oauth_column(engine)
    _secure_sqlite_files(engine.url.render_as_string(hide_password=False), create=False)


class Repository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._session = sessionmaker(bind=engine, expire_on_commit=False, future=True)

    def _session_scope(self) -> Session:
        return self._session()

    # -- admin sessions ------------------------------------------------------
    def create_admin_session(
        self,
        *,
        token_hash: str,
        credential_fingerprint: str,
        now: int,
        expires_at: int,
    ) -> None:
        with self._session_scope() as session, session.begin():
            # Housekeeping: remove sessions that ended over a day ago.
            cutoff = now - 86_400
            session.execute(
                delete(AdminSessionRow).where(
                    or_(
                        AdminSessionRow.expires_at < cutoff,
                        and_(
                            AdminSessionRow.revoked_at.is_not(None),
                            AdminSessionRow.revoked_at < cutoff,
                        ),
                    )
                )
            )
            session.add(
                AdminSessionRow(
                    token_hash=token_hash,
                    credential_fingerprint=credential_fingerprint,
                    created_at=now,
                    last_seen_at=now,
                    expires_at=expires_at,
                    revoked_at=None,
                )
            )

    def get_admin_session(self, token_hash: str) -> AdminSession | None:
        with self._session_scope() as session:
            row = session.scalar(
                select(AdminSessionRow).where(AdminSessionRow.token_hash == token_hash)
            )
            if row is None:
                return None
            return AdminSession(
                id=row.id,
                token_hash=row.token_hash,
                credential_fingerprint=row.credential_fingerprint,
                expires_at=row.expires_at,
                last_seen_at=row.last_seen_at,
                revoked_at=row.revoked_at,
            )

    def touch_admin_session(self, session_id: int, now: int, *, min_interval: int = 30) -> None:
        with self._session_scope() as session, session.begin():
            session.execute(
                update(AdminSessionRow)
                .where(
                    AdminSessionRow.id == session_id,
                    AdminSessionRow.last_seen_at <= now - min_interval,
                )
                .values(last_seen_at=now)
            )

    def revoke_admin_session(self, token_hash: str, now: int) -> None:
        with self._session_scope() as session, session.begin():
            session.execute(
                update(AdminSessionRow)
                .where(
                    AdminSessionRow.token_hash == token_hash,
                    AdminSessionRow.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )

    # -- users & user sessions ----------------------------------------------
    def create_user(self, email: str, password_hash: str, *, google_sub: str | None = None) -> User:
        with self._session_scope() as session, session.begin():
            row = UserRow(email=email, password_hash=password_hash, google_sub=google_sub)
            session.add(row)
            try:
                session.flush()
            except IntegrityError as exc:
                raise ValueError("email already registered") from exc
            return User(
                id=row.id,
                email=row.email,
                password_hash=row.password_hash,
                google_sub=row.google_sub,
            )

    def get_user_by_email(self, email: str) -> User | None:
        with self._session_scope() as session:
            row = session.scalar(select(UserRow).where(UserRow.email == email))
            return (
                User(
                    id=row.id,
                    email=row.email,
                    password_hash=row.password_hash,
                    google_sub=row.google_sub,
                )
                if row
                else None
            )

    def get_user_by_google_sub(self, google_sub: str) -> User | None:
        with self._session_scope() as session:
            row = session.scalar(select(UserRow).where(UserRow.google_sub == google_sub))
            return (
                User(
                    id=row.id,
                    email=row.email,
                    password_hash=row.password_hash,
                    google_sub=row.google_sub,
                )
                if row
                else None
            )

    def link_google_sub(self, user_id: int, google_sub: str) -> None:
        with self._session_scope() as session, session.begin():
            row = session.get(UserRow, user_id)
            if row is not None:
                row.google_sub = google_sub

    def get_user(self, user_id: int) -> User | None:
        with self._session_scope() as session:
            row = session.get(UserRow, user_id)
            return (
                User(
                    id=row.id,
                    email=row.email,
                    password_hash=row.password_hash,
                    google_sub=row.google_sub,
                )
                if row
                else None
            )

    def user_count(self) -> int:
        with self._session_scope() as session:
            return int(session.scalar(select(func.count()).select_from(UserRow)) or 0)

    def create_user_session(
        self, *, user_id: int, token_hash: str, now: int, expires_at: int
    ) -> None:
        with self._session_scope() as session, session.begin():
            cutoff = now - 86_400
            session.execute(
                delete(UserSessionRow).where(
                    or_(
                        UserSessionRow.expires_at < cutoff,
                        and_(
                            UserSessionRow.revoked_at.is_not(None),
                            UserSessionRow.revoked_at < cutoff,
                        ),
                    )
                )
            )
            session.add(
                UserSessionRow(
                    user_id=user_id,
                    token_hash=token_hash,
                    created_at=now,
                    last_seen_at=now,
                    expires_at=expires_at,
                    revoked_at=None,
                )
            )

    def get_user_session(self, token_hash: str) -> UserSession | None:
        with self._session_scope() as session:
            row = session.scalar(
                select(UserSessionRow).where(UserSessionRow.token_hash == token_hash)
            )
            if row is None:
                return None
            return UserSession(
                id=row.id,
                user_id=row.user_id,
                token_hash=row.token_hash,
                expires_at=row.expires_at,
                last_seen_at=row.last_seen_at,
                revoked_at=row.revoked_at,
            )

    def touch_user_session(self, session_id: int, now: int, *, min_interval: int = 30) -> None:
        with self._session_scope() as session, session.begin():
            session.execute(
                update(UserSessionRow)
                .where(
                    UserSessionRow.id == session_id,
                    UserSessionRow.last_seen_at <= now - min_interval,
                )
                .values(last_seen_at=now)
            )

    def revoke_user_session(self, token_hash: str, now: int) -> None:
        with self._session_scope() as session, session.begin():
            session.execute(
                update(UserSessionRow)
                .where(
                    UserSessionRow.token_hash == token_hash,
                    UserSessionRow.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )

    # -- writes -------------------------------------------------------------
    def save_event(self, event: SafetyEvent, *, owner_id: int | None = None) -> None:
        with self._session_scope() as session, session.begin():
            row = session.get(EventRow, event.event_id)
            payload = json.loads(event.model_dump_json())
            if row is None:
                session.add(
                    EventRow(
                        event_id=event.event_id,
                        hazard=event.hazard.value,
                        camera_id=event.camera_id,
                        frame_ref=event.frame_ref,
                        zone=event.zone,
                        captured_at=event.captured_at,
                        confidence=event.confidence,
                        payload=payload,
                        owner_id=owner_id,
                    )
                )
            elif row.owner_id == owner_id:
                row.payload = payload
                row.zone = event.zone
            else:
                # Never let one account's analysis overwrite another's row.
                raise ValueError("event belongs to a different owner")

    def save_report(self, report: IncidentReport) -> None:
        payload = json.loads(report.model_dump_json())
        with self._session_scope() as session, session.begin():
            row = session.scalar(select(ReportRow).where(ReportRow.event_id == report.event_id))
            if row is None:
                row = ReportRow(event_id=report.event_id)
                session.add(row)
            row.severity = report.severity.value
            row.grounded = report.grounded
            row.needs_human_review = report.needs_human_review
            row.confidence = report.confidence
            row.latency_ms = report.latency_ms
            row.model = report.model
            row.citations = [citation.model_dump() for citation in report.citations]
            row.payload = payload

    def record_review(
        self,
        event_id: str,
        decision: str,
        *,
        reviewer: str = "unknown",
        note: str = "",
        owner_id: int | None = None,
        all_owners: bool = True,
    ) -> bool:
        with self._session_scope() as session, session.begin():
            row = session.scalar(
                self._owner_filter(
                    select(ReportRow).where(ReportRow.event_id == event_id),
                    owner_id,
                    all_owners,
                )
            )
            if row is None:
                return False
            session.add(
                ReviewRow(event_id=event_id, decision=decision, reviewer=reviewer, note=note)
            )
            # A review resolves the queue unless it was escalated further.
            row.needs_human_review = decision == "escalated"
            payload = dict(row.payload)
            payload["needs_human_review"] = row.needs_human_review
            row.payload = payload
            return True

    # -- reads --------------------------------------------------------------
    @staticmethod
    def _owner_filter(statement: Any, owner_id: int | None, all_owners: bool) -> Any:
        if all_owners:
            return statement
        statement = statement.join(EventRow, EventRow.event_id == ReportRow.event_id)
        if owner_id is None:
            return statement.where(EventRow.owner_id.is_(None))
        return statement.where(EventRow.owner_id == owner_id)

    def get_report(
        self, event_id: str, *, owner_id: int | None = None, all_owners: bool = True
    ) -> IncidentReport | None:
        with self._session_scope() as session:
            statement = self._owner_filter(
                select(ReportRow).where(ReportRow.event_id == event_id),
                owner_id,
                all_owners,
            )
            row = session.scalar(statement)
            return IncidentReport.model_validate(row.payload) if row else None

    def list_reports(
        self,
        *,
        limit: int = 50,
        needs_review: bool | None = None,
        owner_id: int | None = None,
        all_owners: bool = True,
    ) -> list[IncidentReport]:
        with self._session_scope() as session:
            statement = self._owner_filter(
                select(ReportRow).order_by(ReportRow.id.desc()).limit(limit),
                owner_id,
                all_owners,
            )
            if needs_review is not None:
                statement = statement.where(ReportRow.needs_human_review.is_(needs_review))
            rows = session.scalars(statement).all()
            return [IncidentReport.model_validate(row.payload) for row in rows]

    def reviews_for(
        self, event_id: str, *, owner_id: int | None = None, all_owners: bool = True
    ) -> list[dict[str, Any]]:
        with self._session_scope() as session:
            statement = select(ReviewRow).where(ReviewRow.event_id == event_id)
            if not all_owners:
                statement = statement.join(EventRow, EventRow.event_id == ReviewRow.event_id)
                statement = statement.where(
                    EventRow.owner_id.is_(None)
                    if owner_id is None
                    else EventRow.owner_id == owner_id
                )
            rows = session.scalars(statement.order_by(ReviewRow.id)).all()
            return [
                {
                    "decision": row.decision,
                    "reviewer": row.reviewer,
                    "note": row.note,
                    "created_at": row.created_at.isoformat(),
                }
                for row in rows
            ]

    # -- shared rate-limit store ---------------------------------------------
    @staticmethod
    def _rate_key_hash(bucket: str, key: str) -> str:
        return hashlib.sha256(f"{bucket}:{key}".encode()).hexdigest()

    def _rate_prune(self, session: Session, bucket: str, cutoff: int) -> None:
        session.execute(
            delete(RateLimitHitRow).where(
                RateLimitHitRow.bucket == bucket,
                RateLimitHitRow.hit_at <= cutoff,
            )
        )

    def rate_allow(
        self, bucket: str, key: str, limit: int, window_seconds: int, *, now: int | None = None
    ) -> tuple[bool, int]:
        """Record a hit if the window has room; return (allowed, retry_after)."""
        current = int(time.time()) if now is None else now
        cutoff = current - int(window_seconds)
        key_hash = self._rate_key_hash(bucket, key)
        with self._session_scope() as session, session.begin():
            self._rate_prune(session, bucket, cutoff)
            row = RateLimitHitRow(bucket=bucket, key_hash=key_hash, hit_at=current)
            session.add(row)
            session.flush()
            count = session.scalar(
                select(func.count())
                .select_from(RateLimitHitRow)
                .where(
                    RateLimitHitRow.bucket == bucket,
                    RateLimitHitRow.key_hash == key_hash,
                    RateLimitHitRow.hit_at > cutoff,
                )
            )
            oldest = session.scalar(
                select(func.min(RateLimitHitRow.hit_at)).where(
                    RateLimitHitRow.bucket == bucket,
                    RateLimitHitRow.key_hash == key_hash,
                    RateLimitHitRow.hit_at > cutoff,
                )
            )
            if count is not None and count > limit:
                session.delete(row)
                retry = max(1, int(oldest or current) + int(window_seconds) - current)
                return False, retry
            return True, 0

    def rate_peek(
        self, bucket: str, key: str, limit: int, window_seconds: int, *, now: int | None = None
    ) -> tuple[bool, int]:
        """Check the window without recording a hit (failed-login guard)."""
        current = int(time.time()) if now is None else now
        cutoff = current - int(window_seconds)
        key_hash = self._rate_key_hash(bucket, key)
        with self._session_scope() as session, session.begin():
            self._rate_prune(session, bucket, cutoff)
            count = session.scalar(
                select(func.count())
                .select_from(RateLimitHitRow)
                .where(
                    RateLimitHitRow.bucket == bucket,
                    RateLimitHitRow.key_hash == key_hash,
                    RateLimitHitRow.hit_at > cutoff,
                )
            )
            if count is not None and count >= limit:
                oldest = session.scalar(
                    select(func.min(RateLimitHitRow.hit_at)).where(
                        RateLimitHitRow.bucket == bucket,
                        RateLimitHitRow.key_hash == key_hash,
                        RateLimitHitRow.hit_at > cutoff,
                    )
                )
                return False, max(1, int(oldest or current) + int(window_seconds) - current)
            return True, 0

    def rate_record(self, bucket: str, key: str, *, now: int | None = None) -> None:
        current = int(time.time()) if now is None else now
        key_hash = self._rate_key_hash(bucket, key)
        with self._session_scope() as session, session.begin():
            session.add(RateLimitHitRow(bucket=bucket, key_hash=key_hash, hit_at=current))

    def rate_clear(self, bucket: str, key: str) -> None:
        key_hash = self._rate_key_hash(bucket, key)
        with self._session_scope() as session, session.begin():
            session.execute(
                delete(RateLimitHitRow).where(
                    RateLimitHitRow.bucket == bucket,
                    RateLimitHitRow.key_hash == key_hash,
                )
            )

    def rate_retry_after(
        self, bucket: str, key: str, window_seconds: int, *, now: int | None = None
    ) -> int:
        current = int(time.time()) if now is None else now
        cutoff = current - int(window_seconds)
        key_hash = self._rate_key_hash(bucket, key)
        with self._session_scope() as session:
            oldest = session.scalar(
                select(func.min(RateLimitHitRow.hit_at)).where(
                    RateLimitHitRow.bucket == bucket,
                    RateLimitHitRow.key_hash == key_hash,
                    RateLimitHitRow.hit_at > cutoff,
                )
            )
        if oldest is None:
            return 0
        return max(1, int(oldest) + int(window_seconds) - current)

    # -- chat memory (signed-in users only) ----------------------------------
    def append_chat_turns(self, user_id: int, turns: list[tuple[str, str]]) -> None:
        with self._session_scope() as session, session.begin():
            for role, content in turns:
                session.add(ChatTurnRow(user_id=user_id, role=role, content=content[:2000]))
            session.flush()
            keep = (
                select(ChatTurnRow.id)
                .where(ChatTurnRow.user_id == user_id)
                .order_by(ChatTurnRow.id.desc())
                .limit(50)
                .scalar_subquery()
            )
            session.execute(
                delete(ChatTurnRow).where(
                    ChatTurnRow.user_id == user_id,
                    ChatTurnRow.id.not_in(keep),
                )
            )

    def chat_history(self, user_id: int, *, limit: int = 8) -> list[dict[str, str]]:
        with self._session_scope() as session:
            rows = session.scalars(
                select(ChatTurnRow)
                .where(ChatTurnRow.user_id == user_id)
                .order_by(ChatTurnRow.id.desc())
                .limit(limit)
            ).all()
            return [{"role": row.role, "content": row.content} for row in reversed(rows)]

    def clear_chat_history(self, user_id: int) -> None:
        with self._session_scope() as session, session.begin():
            session.execute(delete(ChatTurnRow).where(ChatTurnRow.user_id == user_id))

    # -- admin monitoring ------------------------------------------------------
    def record_activity(
        self,
        *,
        actor_user_id: int | None,
        actor_label: str,
        kind: str,
        detail: str = "",
    ) -> None:
        with self._session_scope() as session, session.begin():
            session.add(
                ActivityEventRow(
                    actor_user_id=actor_user_id,
                    actor_label=actor_label[:254],
                    kind=kind[:32],
                    detail=detail[:500],
                )
            )

    def list_activity(
        self,
        *,
        user_id: int | None = None,
        kind: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self._session_scope() as session:
            statement = select(ActivityEventRow, UserRow.email).outerjoin(
                UserRow, UserRow.id == ActivityEventRow.actor_user_id
            )
            if user_id is not None:
                statement = statement.where(ActivityEventRow.actor_user_id == user_id)
            if kind:
                statement = statement.where(ActivityEventRow.kind == kind)
            rows = session.execute(
                statement.order_by(ActivityEventRow.id.desc()).limit(limit)
            ).all()
            return [
                {
                    "id": row.id,
                    "actor_user_id": row.actor_user_id,
                    "actor": email or row.actor_label or "unknown",
                    "kind": row.kind,
                    "detail": row.detail,
                    "created_at": row.created_at.isoformat(),
                }
                for row, email in rows
            ]

    def admin_user_summaries(self) -> list[dict[str, Any]]:
        with self._session_scope() as session:
            users = session.scalars(select(UserRow).order_by(UserRow.id)).all()
            summaries: list[dict[str, Any]] = []
            for user in users:
                events_count = session.scalar(
                    select(func.count()).select_from(EventRow).where(EventRow.owner_id == user.id)
                )
                reports_count = session.scalar(
                    select(func.count())
                    .select_from(ReportRow)
                    .join(EventRow, EventRow.event_id == ReportRow.event_id)
                    .where(EventRow.owner_id == user.id)
                )
                needs_review = session.scalar(
                    select(func.count())
                    .select_from(ReportRow)
                    .join(EventRow, EventRow.event_id == ReportRow.event_id)
                    .where(
                        EventRow.owner_id == user.id,
                        ReportRow.needs_human_review.is_(True),
                    )
                )
                chats_count = session.scalar(
                    select(func.count())
                    .select_from(ChatTurnRow)
                    .where(ChatTurnRow.user_id == user.id)
                )
                last_activity = session.scalar(
                    select(func.max(ActivityEventRow.created_at)).where(
                        ActivityEventRow.actor_user_id == user.id
                    )
                )
                summaries.append(
                    {
                        "id": user.id,
                        "email": user.email,
                        "created_at": user.created_at.isoformat(),
                        "findings": int(events_count or 0),
                        "reports": int(reports_count or 0),
                        "needs_review": int(needs_review or 0),
                        "chats": int(chats_count or 0),
                        "last_activity_at": last_activity.isoformat() if last_activity else None,
                    }
                )
            return summaries

    def admin_user_chats(self, user_id: int, *, limit: int = 50) -> list[dict[str, Any]]:
        with self._session_scope() as session:
            rows = session.scalars(
                select(ChatTurnRow)
                .where(ChatTurnRow.user_id == user_id)
                .order_by(ChatTurnRow.id.desc())
                .limit(limit)
            ).all()
            return [
                {
                    "role": row.role,
                    "content": row.content,
                    "created_at": row.created_at.isoformat(),
                }
                for row in reversed(rows)
            ]

    def count_reports(self, *, owner_id: int | None = None, all_owners: bool = True) -> int:
        with self._session_scope() as session:
            statement = self._owner_filter(
                select(func.count()).select_from(ReportRow), owner_id, all_owners
            )
            return int(session.scalar(statement) or 0)

    def ping(self) -> None:
        """Cheap readiness probe for the database."""
        with self.engine.connect() as connection:
            connection.execute(text("SELECT 1"))

    def stats(self, *, owner_id: int | None = None, all_owners: bool = True) -> dict[str, Any]:
        with self._session_scope() as session:
            total_statement = self._owner_filter(
                select(func.count()).select_from(ReportRow), owner_id, all_owners
            )
            total = session.scalar(total_statement) or 0
            severity_statement = self._owner_filter(
                select(ReportRow.severity, func.count()).select_from(ReportRow),
                owner_id,
                all_owners,
            )
            by_severity = dict(
                session.execute(severity_statement.group_by(ReportRow.severity)).all()
            )
            pending_statement = self._owner_filter(
                select(func.count())
                .select_from(ReportRow)
                .where(ReportRow.needs_human_review.is_(True)),
                owner_id,
                all_owners,
            )
            pending = session.scalar(pending_statement)
            grounded_statement = self._owner_filter(
                select(func.count()).select_from(ReportRow).where(ReportRow.grounded.is_(True)),
                owner_id,
                all_owners,
            )
            grounded = session.scalar(grounded_statement)
        return {
            "reports": total,
            "by_severity": by_severity,
            "needs_review": pending or 0,
            "grounded": grounded or 0,
            "grounded_rate": round((grounded or 0) / total, 3) if total else 0.0,
        }
