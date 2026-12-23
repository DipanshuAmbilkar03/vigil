from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.conftest import image_bytes
from vigil.api.main import create_app
from vigil.config import Settings
from vigil.llm.fake import FakeLLM
from vigil.schemas import Detection, FrameObservations

SAMPLE = Path(__file__).resolve().parents[1] / "data" / "samples" / "north-03-hazard.json"


@pytest.fixture
def client(settings: Settings, seeded_store) -> TestClient:
    app = create_app(settings, llm=FakeLLM(), store=seeded_store)
    with TestClient(app) as test_client:
        yield test_client


def test_health_reports_backends(client: TestClient) -> None:
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["vector_backend"] == "memory"
    assert body["chunks"] > 20
    assert body["llm_backend"] == "fake"
    assert body["llm_model"] == "fake-policy-responder"
    assert body["detector_model"]
    assert body["version"]
    assert body["database_backend"] == "sqlite"
    assert body["database_location"]
    assert body["vector_location"]
    assert body["policies_location"]


def test_policies_returns_readable_library(client: TestClient) -> None:
    body = client.get("/policies").json()
    assert body["clause_count"] == client.get("/health").json()["chunks"]
    assert body["synthetic"] is True
    assert "synthetic" in body["notice"].lower()
    assert "not statutory text" in body["notice"].lower()

    documents = {doc["source"].rsplit("/", 1)[-1]: doc for doc in body["documents"]}
    manual = documents["site-safety-manual.md"]
    assert manual["title"] == "Meridian Construction — Site Safety Manual"
    assert manual["owner"] == "HSE Manager"
    assert manual["revision"] == "v3.2"
    assert manual["clause_count"] == len(manual["clauses"])
    assert len({clause["clause_id"] for clause in manual["clauses"]}) == manual["clause_count"]

    head = next(clause for clause in manual["clauses"] if clause["clause_id"] == "HCS-2.2")
    assert head["title"] == "Head protection"
    assert "chin strap" in head["text"]
    assert "ppe_missing_helmet" in head["hazards"]
    assert head["synthetic"] is True
    assert head["document_revision"] == "v3.2"
    assert not any(clause["clause_id"] == "Meridian" for clause in manual["clauses"])
    assert any(clause["clause_id"] == "HCS-2.5" for clause in manual["clauses"])

    traffic = documents["traffic-management-plan.md"]
    assert traffic["title"] == "Meridian Construction — Traffic Management Plan"
    assert {clause["clause_id"] for clause in traffic["clauses"]} >= {"TMP-2.1", "TMP-3.1"}


def test_analyze_enriches_citations_and_rule_checks(client: TestClient) -> None:
    payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
    reports = client.post("/analyze", json=payload).json()
    by_hazard = {report["hazard"]: report for report in reports}

    helmet = by_hazard["ppe_missing_helmet"]
    citation = helmet["citations"][0]
    assert citation["clause_id"] == "HCS-2.2"
    assert "Head protection is mandatory" in citation["text"]
    assert citation["document_title"] == "Meridian Construction — Site Safety Manual"
    assert citation["verified"] is True
    assert citation["quote_verified"] is True
    assert citation["applicable"] is True
    assert {check["id"] for check in helmet["rule_checks"]} == {
        "citation_resolution",
        "quote_verbatim",
        "clause_applicability",
        "severity_floor",
        "human_review",
    }

    proximity = by_hazard["pedestrian_vehicle_proximity"]
    assert proximity["severity"] == "critical"
    assert proximity["needs_human_review"] is True
    assert proximity["citations"][0]["clause_id"] == "HCS-4.1"

    listed = client.get("/reports").json()
    assert all(report["citations"][0]["text"] for report in listed)


def test_old_report_citations_are_hydrated_on_read(client: TestClient) -> None:
    payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
    reports = client.post("/analyze", json=payload).json()
    event_id = reports[0]["event_id"]
    svc = client.app.state.services
    stored = svc.repo.get_report(event_id)
    assert stored is not None
    legacy = stored.model_copy(
        update={
            "citations": [
                citation.model_copy(update={"text": "", "document_title": ""})
                for citation in stored.citations
            ]
        }
    )
    svc.repo.save_report(legacy)

    detail = client.get(f"/reports/{event_id}").json()
    citation = detail["report"]["citations"][0]
    assert citation["text"]
    assert citation["document_title"] == "Meridian Construction — Site Safety Manual"
    assert citation["verified"] is True


def test_search_returns_clauses(client: TestClient) -> None:
    body = client.get("/search", params={"q": "head protection", "k": 3}).json()
    assert body["query"] == "head protection"
    assert len(body["chunks"]) <= 3
    assert body["chunks"][0]["clause_id"]


def test_analyze_persists_reports(client: TestClient) -> None:
    payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
    response = client.post("/analyze", json=payload)
    assert response.status_code == 200, response.text
    reports = response.json()
    assert len(reports) == 4
    assert all(report["grounded"] for report in reports)
    assert all("Assessed severity" not in report["summary"] for report in reports)
    assert {report["hazard"] for report in reports} == {
        "ppe_missing_helmet",
        "ppe_missing_vest",
        "unauthorized_zone",
        "pedestrian_vehicle_proximity",
    }

    listed = client.get("/reports").json()
    assert len(listed) == 4


def test_analyze_is_idempotent(client: TestClient) -> None:
    payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
    client.post("/analyze", json=payload)
    client.post("/analyze", json=payload)
    assert len(client.get("/reports").json()) == 4


def test_report_detail_and_review_flow(client: TestClient) -> None:
    payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
    reports = client.post("/analyze", json=payload).json()
    event_id = reports[0]["event_id"]

    detail = client.get(f"/reports/{event_id}").json()
    assert detail["report"]["event_id"] == event_id
    assert detail["reviews"] == []

    reviewed = client.post(
        f"/reports/{event_id}/review",
        params={"decision": "approved", "reviewer": "hse.manager", "note": "confirmed"},
    )
    assert reviewed.status_code == 200
    assert reviewed.json()["status"] == "approved"

    detail = client.get(f"/reports/{event_id}").json()
    assert detail["reviews"][0]["reviewer"] == "hse.manager"


def test_review_decisions_update_the_review_queue(client: TestClient) -> None:
    payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
    reports = client.post("/analyze", json=payload).json()
    svc = client.app.state.services

    # Force two reports into the queue so the transition is observable.
    for report in reports[:2]:
        stored = svc.repo.get_report(report["event_id"])
        assert stored is not None
        svc.repo.save_report(stored.model_copy(update={"needs_human_review": True}))
    # The proximity finding is critical and HCS-5.3 already requires review,
    # so forcing the first two reports gives three items in the queue.
    assert client.get("/stats").json()["needs_review"] == 3

    approved, escalated = reports[0]["event_id"], reports[1]["event_id"]
    response = client.post(
        f"/reports/{approved}/review",
        params={"decision": "approved", "reviewer": "hse.manager"},
    )
    assert response.status_code == 200
    assert client.get("/stats").json()["needs_review"] == 2
    assert client.get(f"/reports/{approved}").json()["report"]["needs_human_review"] is False

    client.post(
        f"/reports/{escalated}/review",
        params={"decision": "escalated", "reviewer": "hse.manager"},
    )
    assert client.get("/stats").json()["needs_review"] == 2
    assert client.get(f"/reports/{escalated}").json()["report"]["needs_human_review"] is True


def test_review_unknown_report_is_404(client: TestClient) -> None:
    response = client.post("/reports/does-not-exist/review", params={"decision": "approved"})
    assert response.status_code == 404


def test_invalid_review_decision_is_rejected(client: TestClient) -> None:
    payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
    event_id = client.post("/analyze", json=payload).json()[0]["event_id"]
    response = client.post(f"/reports/{event_id}/review", params={"decision": "maybe"})
    assert response.status_code == 422


def test_stats(client: TestClient) -> None:
    payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
    client.post("/analyze", json=payload)
    stats = client.get("/stats").json()
    assert stats["reports"] == 4
    assert stats["grounded"] >= 3
    assert 0.0 <= stats["grounded_rate"] <= 1.0


def test_ingest_replaces_corpus(client: TestClient) -> None:
    policy = (
        b"## HCS-8.1 Asbestos\n\nAsbestos work requires a licensed contractor and air monitoring."
    )
    response = client.post(
        "/ingest",
        files=[("files", ("asbestos.md", policy, "text/markdown"))],
        data={"replace": "true"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["chunks"] == 1

    hits = client.get("/search", params={"q": "asbestos licensed contractor"}).json()
    assert hits["chunks"][0]["clause_id"] == "HCS-8.1"


def test_analyze_rejects_malformed_payload(client: TestClient) -> None:
    response = client.post("/analyze", json={"camera_id": "x", "detections": "nope"})
    assert response.status_code == 422


def test_image_endpoint_explains_missing_vision_extra(client: TestClient) -> None:
    from vigil.vision.detector import yolo_available

    response = client.post("/analyze/image", files={"file": ("f.jpg", b"not-an-image")})
    if yolo_available():
        assert response.status_code in {422, 500}
    else:
        assert response.status_code == 501
        assert "vision extra" in response.json()["detail"]


# --------------------------------------------------------------------------- #
# Spec IMG-1..IMG-5: image upload contract
# --------------------------------------------------------------------------- #
class _StubDetector:
    def __init__(self) -> None:
        self.received: list[bytes] = []

    def detect(self, image, *, camera_id="upload", frame_ref="upload", zones=None):
        if isinstance(image, bytes):
            self.received.append(image)
        return FrameObservations(
            camera_id=camera_id,
            frame_ref=frame_ref,
            width=640,
            height=480,
            detections=[
                Detection(label="person", confidence=0.9, bbox=(0.1, 0.1, 0.4, 0.8)),
            ],
        )


def _enable_vision(monkeypatch, detector) -> None:
    monkeypatch.setattr("vigil.api.routes.yolo_available", lambda: True)
    monkeypatch.setattr("vigil.vision.detector.build_detector", lambda settings: detector)


def test_image_response_reports_quality_metadata(
    settings: Settings, seeded_store, monkeypatch
) -> None:
    detector = _StubDetector()
    _enable_vision(monkeypatch, detector)
    app = create_app(settings, llm=FakeLLM(), store=seeded_store)
    small = image_bytes((320, 200), fmt="PNG")

    with TestClient(app) as http:
        response = http.post("/analyze/image", files={"file": ("phone.png", small, "image/png")})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["image"]["width"] == 320
    assert body["image"]["height"] == 200
    assert body["image"]["format"] == "PNG"
    assert body["image"]["orientation_applied"] is False
    assert body["image"]["warnings"]
    assert body["warnings"] == body["image"]["warnings"]
    assert any("resolution" in warning.lower() for warning in body["warnings"])
    assert body["reports"]  # detection still runs; warning is non-blocking
    assert detector.received and detector.received[0][:2] == b"\xff\xd8"


def test_vision_model_is_loaded_once_across_requests(
    settings: Settings, seeded_store, monkeypatch, jpeg_bytes: bytes
) -> None:
    loads = {"count": 0}

    def factory(settings: Settings):
        loads["count"] += 1
        return _StubDetector()

    monkeypatch.setattr("vigil.api.routes.yolo_available", lambda: True)
    monkeypatch.setattr("vigil.vision.detector.build_detector", factory)
    app = create_app(settings, llm=FakeLLM(), store=seeded_store)

    with TestClient(app) as http:
        for _ in range(2):
            response = http.post(
                "/analyze/image", files={"file": ("frame.jpg", jpeg_bytes, "image/jpeg")}
            )
            assert response.status_code == 200, response.text

    assert loads["count"] == 1


def test_image_rejects_non_image_bytes(client: TestClient, monkeypatch) -> None:
    class NeverCalled:
        def detect(self, *args, **kwargs):  # pragma: no cover - must not run
            raise AssertionError("detector should not be called for invalid input")

    _enable_vision(monkeypatch, NeverCalled())
    response = client.post(
        "/analyze/image", files={"file": ("photo.jpg", b"not an image at all", "image/jpeg")}
    )
    assert response.status_code == 422
    assert "readable image" in response.json()["detail"]


def test_image_rejects_unsupported_format(client: TestClient, monkeypatch) -> None:
    _enable_vision(monkeypatch, _StubDetector())
    gif = image_bytes((640, 480), fmt="GIF")
    response = client.post("/analyze/image", files={"file": ("photo.gif", gif, "image/gif")})
    assert response.status_code == 422
    assert "JPEG, PNG, or WebP" in response.json()["detail"]


def test_image_pixel_limit_is_enforced(settings: Settings, seeded_store, monkeypatch) -> None:
    _enable_vision(monkeypatch, _StubDetector())
    limited = settings.model_copy(update={"max_image_pixels": 100_000})
    app = create_app(limited, llm=FakeLLM(), store=seeded_store)
    large = image_bytes((500, 500), fmt="PNG")

    with TestClient(app) as http:
        response = http.post("/analyze/image", files={"file": ("huge.png", large, "image/png")})

    assert response.status_code == 422
    assert "too large" in response.json()["detail"]


# --------------------------------------------------------------------------- #
# Spec LLM-3: provider outage degrades to the human review queue
# --------------------------------------------------------------------------- #
class _FailingLLM:
    model = "failing-provider"

    def complete(
        self,
        *,
        system,
        prompt,
        json_schema=None,
        temperature=0.0,
        max_tokens=1200,
        image_data_url=None,
    ):
        from vigil.llm import LLMError

        raise LLMError("upstream provider unavailable")


def test_llm_outage_degrades_to_review_queue(settings: Settings, seeded_store) -> None:
    app = create_app(settings, llm=_FailingLLM(), store=seeded_store)
    payload = json.loads(SAMPLE.read_text(encoding="utf-8"))

    with TestClient(app) as http:
        response = http.post("/analyze", json=payload)
        stored = http.get("/reports").json()
        stats = http.get("/stats").json()

    assert response.status_code == 200, response.text
    reports = response.json()
    assert len(reports) == 4
    assert all(report["needs_human_review"] for report in reports)
    assert all(not report["grounded"] for report in reports)
    assert all(report["citations"] == [] for report in reports)
    assert all("unavailable" in report["rationale"].lower() for report in reports)
    expected_severity = {
        "ppe_missing_helmet": "high",
        "ppe_missing_vest": "medium",
        "unauthorized_zone": "high",
        "pedestrian_vehicle_proximity": "critical",
    }
    for report in reports:
        assert report["severity"] == expected_severity[report["hazard"]]
    assert len(stored) == 4
    assert stats["needs_review"] == 4
    assert stats["grounded"] == 0


# --------------------------------------------------------------------------- #
# Spec API-1: analysis does not block the event loop
# --------------------------------------------------------------------------- #
def test_health_stays_responsive_during_analysis(
    settings: Settings, seeded_store, monkeypatch, jpeg_bytes: bytes
) -> None:
    started = threading.Event()
    finished = threading.Event()

    class SlowDetector:
        def detect(self, image, *, camera_id="upload", frame_ref="upload", zones=None):
            started.set()
            time.sleep(0.8)
            finished.set()
            return FrameObservations(
                camera_id=camera_id, frame_ref=frame_ref, width=640, height=480
            )

    _enable_vision(monkeypatch, SlowDetector())
    app = create_app(settings, llm=FakeLLM(), store=seeded_store)

    async def scenario() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                task = asyncio.create_task(
                    http.post(
                        "/analyze/image",
                        files={"file": ("frame.jpg", jpeg_bytes, "image/jpeg")},
                    )
                )
                while not started.is_set():
                    await asyncio.sleep(0.01)
                began = time.perf_counter()
                health = await http.get("/health")
                elapsed = time.perf_counter() - began
                overlapped = not finished.is_set()
                analysis = await task
                return health, analysis, overlapped, elapsed

    health, analysis, overlapped, elapsed = asyncio.run(scenario())

    assert health.status_code == 200
    assert analysis.status_code == 200, analysis.text
    assert overlapped, "/health waited for CPU-bound analysis"
    assert elapsed < 0.5
