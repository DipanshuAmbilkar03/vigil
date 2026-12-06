from __future__ import annotations

from fastapi.testclient import TestClient
from pydantic import SecretStr

from vigil.api.main import create_app
from vigil.config import Settings

OBSERVATIONS = {
    "camera_id": "cam-test",
    "frame_ref": "frame.jpg",
    "width": 640,
    "height": 480,
    "detections": [],
}


def make_client(settings: Settings) -> TestClient:
    return TestClient(create_app(settings))


def test_write_endpoints_are_open_without_a_key(settings: Settings) -> None:
    with make_client(settings) as client:
        assert client.post("/analyze", json=OBSERVATIONS).status_code == 200


def test_api_key_protects_write_endpoints(settings: Settings) -> None:
    secured = settings.model_copy(update={"api_key": SecretStr("s3cret")})
    with make_client(secured) as client:
        assert client.post("/analyze", json=OBSERVATIONS).status_code == 401

        wrong = client.post("/analyze", json=OBSERVATIONS, headers={"Authorization": "Bearer nope"})
        assert wrong.status_code == 401
        assert wrong.headers["www-authenticate"] == "Bearer"

        allowed = client.post(
            "/analyze", json=OBSERVATIONS, headers={"Authorization": "Bearer s3cret"}
        )
        assert allowed.status_code == 200

        # Reads stay open so dashboards and health probes work without a key.
        assert client.get("/health").status_code == 200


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
