from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

from vigil.cli import cmd_detect
from vigil.schemas import Detection, FrameObservations, HazardType, IncidentReport, Severity


class FakeDetector:
    def __init__(self, observations: FrameObservations) -> None:
        self.observations = observations

    def detect(self, image, *, camera_id="cam-01", frame_ref="frame", zones=None):
        return self.observations


class FakeAgent:
    def __init__(self) -> None:
        self.seen: list[str] = []

    def analyze(self, event):
        self.seen.append(event.event_id)
        return IncidentReport(
            event_id=event.event_id,
            hazard=event.hazard,
            hazard_label="Missing head protection",
            severity=Severity.HIGH,
            summary="Worker without a helmet",
            rationale="No helmet overlaps the person's head.",
            required_actions=["Stop work and provide a helmet."],
            citations=[],
            camera_id=event.camera_id,
            frame_ref=event.frame_ref,
            captured_at=datetime(2026, 12, 7, tzinfo=UTC),
        )


class FakeRepo:
    def save_event(self, event) -> None: ...

    def save_report(self, report) -> None: ...


def fake_services(agent: FakeAgent) -> SimpleNamespace:
    return SimpleNamespace(
        settings=SimpleNamespace(ppe_iou_threshold=0.30),
        agent=agent,
        repo=FakeRepo(),
    )


def person_only() -> FrameObservations:
    return FrameObservations(
        camera_id="cam-test",
        frame_ref="worker.jpg",
        width=640,
        height=480,
        detections=[Detection(label="person", confidence=0.91, bbox=(0.1, 0.1, 0.5, 0.95))],
    )


def test_detect_runs_events_through_agent(tmp_path, monkeypatch, capsys) -> None:
    agent = FakeAgent()
    monkeypatch.setattr("vigil.cli._services", lambda: fake_services(agent))
    monkeypatch.setattr(
        "vigil.vision.detector.build_detector", lambda settings: FakeDetector(person_only())
    )

    observations_out = tmp_path / "observations.json"
    code = cmd_detect(
        SimpleNamespace(
            image="worker.jpg",
            zones=None,
            camera_id="cam-test",
            observations_out=str(observations_out),
        )
    )

    assert code == 0
    reports = json.loads(capsys.readouterr().out)
    assert reports[0]["hazard"] == HazardType.PPE_MISSING_HELMET.value
    assert reports[0]["camera_id"] == "cam-test"
    assert observations_out.exists()
    assert len(agent.seen) == 2  # missing helmet and missing vest


def test_detect_reports_empty_frame(monkeypatch, capsys) -> None:
    monkeypatch.setattr("vigil.cli._services", lambda: fake_services(FakeAgent()))
    monkeypatch.setattr(
        "vigil.vision.detector.build_detector", lambda settings: FakeDetector(person_only())
    )
    # A frame with PPE but no person produces no events.
    observations = FrameObservations(
        frame_ref="empty.jpg",
        detections=[Detection(label="helmet", confidence=0.8, bbox=(0.1, 0.1, 0.2, 0.2))],
    )
    monkeypatch.setattr(
        "vigil.vision.detector.build_detector", lambda settings: FakeDetector(observations)
    )

    code = cmd_detect(
        SimpleNamespace(image="empty.jpg", zones=None, camera_id="cam-01", observations_out=None)
    )

    assert code == 0
    assert "no hazards detected" in capsys.readouterr().out
