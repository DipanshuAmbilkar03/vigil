from __future__ import annotations

from fastapi.testclient import TestClient
from pydantic import SecretStr

from vigil.api.main import create_app
from vigil.config import Settings
from vigil.schemas import Detection, FrameObservations

OBSERVATIONS = {
    "camera_id": "cam-test",
    "frame_ref": "frame.jpg",
    "width": 640,
    "height": 480,
    "detections": [],
}

ADMIN = {"Authorization": "Bearer s3cret"}


class FakeDetector:
    def detect(self, image, *, camera_id="upload", frame_ref="upload", zones=None):
        return FrameObservations(
            camera_id=camera_id,
            frame_ref=frame_ref,
            width=640,
            height=480,
            detections=[
                Detection(label="person", confidence=0.91, bbox=(0.1, 0.1, 0.5, 0.95)),
            ],
        )


def make_client(settings: Settings) -> TestClient:
    return TestClient(create_app(settings))


def enable_fake_vision(monkeypatch) -> None:
    monkeypatch.setattr("vigil.api.routes.yolo_available", lambda: True)
    monkeypatch.setattr("vigil.vision.detector.build_detector", lambda settings: FakeDetector())


def test_admin_endpoints_are_open_without_a_key(settings: Settings) -> None:
    with make_client(settings) as client:
        status = client.get("/auth/status").json()
        assert status == {"required": False, "authenticated": True}
        assert client.post("/analyze", json=OBSERVATIONS).status_code == 200


def test_api_key_protects_admin_endpoints(settings: Settings) -> None:
    secured = settings.model_copy(update={"api_key": SecretStr("s3cret")})
    with make_client(secured) as client:
        assert client.get("/auth/status").json() == {
            "required": True,
            "authenticated": False,
        }
        assert client.get("/auth/status", headers=ADMIN).json()["authenticated"] is True

        denied = client.post("/analyze", json=OBSERVATIONS)
        assert denied.status_code == 401
        assert denied.headers["www-authenticate"] == "Bearer"

        wrong = client.post("/analyze", json=OBSERVATIONS, headers={"Authorization": "Bearer nope"})
        assert wrong.status_code == 401

        assert client.post("/ingest").status_code == 401
        assert (
            client.post("/reports/anything/review", params={"decision": "approved"}).status_code
            == 401
        )

        allowed = client.post("/analyze", json=OBSERVATIONS, headers=ADMIN)
        assert allowed.status_code == 200

        assert (
            client.post(
                "/reports/anything/review", params={"decision": "approved"}, headers=ADMIN
            ).status_code
            == 404
        )

        # Reads stay open so dashboards and health probes work without a key.
        assert client.get("/health").status_code == 200
        assert client.get("/reports").status_code == 200


def test_public_health_hides_internals(settings: Settings) -> None:
    secured = settings.model_copy(update={"api_key": SecretStr("s3cret")})
    with make_client(secured) as client:
        public = client.get("/health").json()
        assert public["auth_required"] is True
        assert "llm_backend" not in public
        assert "database_location" not in public

        admin = client.get("/health", headers=ADMIN).json()
        assert admin["llm_backend"] == "fake"
        assert admin["database_backend"] == "sqlite"


def test_public_image_preview_does_not_persist(settings: Settings, monkeypatch) -> None:
    enable_fake_vision(monkeypatch)
    secured = settings.model_copy(update={"api_key": SecretStr("s3cret")})
    with make_client(secured) as client:
        preview = client.post(
            "/analyze/image", files={"file": ("frame.jpg", b"fake-image", "image/jpeg")}
        )
        assert preview.status_code == 200
        assert preview.json()["saved"] is False
        assert preview.json()["reports"]
        assert client.get("/reports").json() == []

        saved = client.post(
            "/analyze/image",
            files={"file": ("frame.jpg", b"fake-image", "image/jpeg")},
            headers=ADMIN,
        )
        assert saved.status_code == 200
        assert saved.json()["saved"] is True
        assert len(client.get("/reports").json()) == len(saved.json()["reports"])


def test_image_preview_is_rate_limited(settings: Settings, monkeypatch) -> None:
    enable_fake_vision(monkeypatch)
    limited = settings.model_copy(update={"analyze_rate_limit": 1})
    with make_client(limited) as client:
        first = client.post(
            "/analyze/image", files={"file": ("frame.jpg", b"fake-image", "image/jpeg")}
        )
        assert first.status_code == 200
        second = client.post(
            "/analyze/image", files={"file": ("frame.jpg", b"fake-image", "image/jpeg")}
        )
        assert second.status_code == 429
        assert int(second.headers["retry-after"]) >= 1


def test_upload_limit_applies_before_vision(settings: Settings) -> None:
    limited = settings.model_copy(update={"max_upload_mb": 1})
    with make_client(limited) as client:
        too_big = b"x" * (1024 * 1024 + 1)
        response = client.post(
            "/analyze/image",
            files={"file": ("big.jpg", too_big, "image/jpeg")},
        )
    assert response.status_code == 413
    assert "1 MB" in response.json()["detail"]


def test_ready_checks_the_database(settings: Settings) -> None:
    with make_client(settings) as client:
        response = client.get("/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"]["database"] is True
    assert body["checks"]["vector_store"] is True


def test_cors_origins_come_from_settings(settings: Settings) -> None:
    restricted = settings.model_copy(update={"cors_origins": ["https://app.example"]})
    with make_client(restricted) as client:
        response = client.get("/health", headers={"Origin": "https://app.example"})
    assert response.headers["access-control-allow-origin"] == "https://app.example"


def test_production_hides_docs_and_wildcard_cors(settings: Settings) -> None:
    secured = settings.model_copy(
        update={"env": "prod", "api_key": SecretStr("s3cret"), "cors_origins": ["*"]}
    )
    with make_client(secured) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404
        response = client.get("/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in response.headers


def test_security_headers_are_present(settings: Settings) -> None:
    with make_client(settings) as client:
        response = client.get("/health")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_prod_without_a_key_warns(settings: Settings, caplog) -> None:
    with caplog.at_level("WARNING"), make_client(settings.model_copy(update={"env": "prod"})):
        pass
    assert "VIGIL_API_KEY is unset" in caplog.text


def test_blank_env_values_and_comma_origins(monkeypatch) -> None:
    monkeypatch.setenv("VIGIL_API_KEY", "")
    monkeypatch.setenv("VIGIL_YOLO_LABEL_MAP", "")
    monkeypatch.setenv("VIGIL_CORS_ORIGINS", "https://a.example, https://b.example")

    config = Settings(_env_file=None)

    assert config.api_key is None
    assert config.yolo_label_map is None
    assert config.cors_origins == ["https://a.example", "https://b.example"]
