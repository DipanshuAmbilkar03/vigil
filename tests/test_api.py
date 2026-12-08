from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from vigil.api.main import create_app
from vigil.config import Settings
from vigil.llm.fake import FakeLLM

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
    assert client.get("/stats").json()["needs_review"] == 2

    approved, escalated = reports[0]["event_id"], reports[1]["event_id"]
    response = client.post(
        f"/reports/{approved}/review",
        params={"decision": "approved", "reviewer": "hse.manager"},
    )
    assert response.status_code == 200
    assert client.get("/stats").json()["needs_review"] == 1
    assert client.get(f"/reports/{approved}").json()["report"]["needs_human_review"] is False

    client.post(
        f"/reports/{escalated}/review",
        params={"decision": "escalated", "reviewer": "hse.manager"},
    )
    assert client.get("/stats").json()["needs_review"] == 1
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
