"""Persistence for events, reports and human reviews.

SQLAlchemy 2.0 with a JSON payload alongside typed columns: the typed columns
serve the dashboard queries, the payload is the exact Pydantic document the API
returns. That means the audit record is byte-for-byte what the model produced,
which matters when a report is contested.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    func,
    select,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from vigil.schemas import IncidentReport, SafetyEvent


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
    event_id: Mapped[str] = mapped_column(ForeignKey("events.event_id"), index=True)
    decision: Mapped[str] = mapped_column(String(32))
    reviewer: Mapped[str] = mapped_column(String(128), default="unknown")
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


def make_engine(url: str) -> Engine:
    kwargs: dict[str, Any] = {"pool_pre_ping": True, "future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    return create_engine(url, **kwargs)


def init_db(engine: Engine) -> None:
    Base.metadata.create_all(engine)


class Repository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._session = sessionmaker(bind=engine, expire_on_commit=False, future=True)

    def _session_scope(self) -> Session:
        return self._session()

    # -- writes -------------------------------------------------------------
    def save_event(self, event: SafetyEvent) -> None:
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
                    )
                )
            else:
                row.payload = payload
                row.zone = event.zone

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
        self, event_id: str, decision: str, *, reviewer: str = "unknown", note: str = ""
    ) -> None:
        with self._session_scope() as session, session.begin():
            session.add(
                ReviewRow(event_id=event_id, decision=decision, reviewer=reviewer, note=note)
            )
            row = session.scalar(select(ReportRow).where(ReportRow.event_id == event_id))
            if row is not None:
                # A review resolves the queue unless it was escalated further.
                row.needs_human_review = decision == "escalated"
                payload = dict(row.payload)
                payload["needs_human_review"] = row.needs_human_review
                row.payload = payload

    # -- reads --------------------------------------------------------------
    def get_report(self, event_id: str) -> IncidentReport | None:
        with self._session_scope() as session:
            row = session.scalar(select(ReportRow).where(ReportRow.event_id == event_id))
            return IncidentReport.model_validate(row.payload) if row else None

    def list_reports(
        self, *, limit: int = 50, needs_review: bool | None = None
    ) -> list[IncidentReport]:
        with self._session_scope() as session:
            statement = select(ReportRow).order_by(ReportRow.id.desc()).limit(limit)
            if needs_review is not None:
                statement = statement.where(ReportRow.needs_human_review.is_(needs_review))
            rows = session.scalars(statement).all()
            return [IncidentReport.model_validate(row.payload) for row in rows]

    def reviews_for(self, event_id: str) -> list[dict[str, Any]]:
        with self._session_scope() as session:
            rows = session.scalars(
                select(ReviewRow).where(ReviewRow.event_id == event_id).order_by(ReviewRow.id)
            ).all()
            return [
                {
                    "decision": row.decision,
                    "reviewer": row.reviewer,
                    "note": row.note,
                    "created_at": row.created_at.isoformat(),
                }
                for row in rows
            ]

    def ping(self) -> None:
        """Cheap readiness probe for the database."""
        with self.engine.connect() as connection:
            connection.execute(text("SELECT 1"))

    def stats(self) -> dict[str, Any]:
        with self._session_scope() as session:
            total = session.scalar(select(func.count()).select_from(ReportRow)) or 0
            by_severity = dict(
                session.execute(
                    select(ReportRow.severity, func.count()).group_by(ReportRow.severity)
                ).all()
            )
            pending = session.scalar(
                select(func.count())
                .select_from(ReportRow)
                .where(ReportRow.needs_human_review.is_(True))
            )
            grounded = session.scalar(
                select(func.count()).select_from(ReportRow).where(ReportRow.grounded.is_(True))
            )
        return {
            "reports": total,
            "by_severity": by_severity,
            "needs_review": pending or 0,
            "grounded": grounded or 0,
            "grounded_rate": round((grounded or 0) / total, 3) if total else 0.0,
        }
