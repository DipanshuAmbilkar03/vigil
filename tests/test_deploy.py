from __future__ import annotations

from fastapi.testclient import TestClient
from pydantic import SecretStr

from vigil.api.auth import COOKIE_NAME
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
PASSWORD = "correct horse battery staple"


def password_settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "admin_password": SecretStr(PASSWORD),
            "session_secret": SecretStr("test-session-secret"),
        }
    )


def sign_in(client: TestClient) -> None:
    response = client.post("/auth/login", json={"password": PASSWORD})
    assert response.status_code == 200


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


def test_admin_endpoints_are_open_without_a_credential(settings: Settings) -> None:
    with make_client(settings) as client:
        status = client.get("/auth/status").json()
        assert status == {
            "required": False,
            "authenticated": True,
            "method": "none",
            "google": False,
        }
        assert client.post("/analyze", json=OBSERVATIONS).status_code == 200


def test_api_key_protects_admin_endpoints(settings: Settings) -> None:
    secured = settings.model_copy(update={"api_key": SecretStr("s3cret")})
    with make_client(secured) as client:
        assert client.get("/auth/status").json() == {
            "required": True,
            "authenticated": False,
            "method": "token",
            "google": False,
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

        # Public health stays readable; stored incident data requires auth.
        assert client.get("/health").status_code == 200
        for path in ("/reports", "/stats", "/reports/anything"):
            assert client.get(path).status_code == 401
        assert client.get("/reports", headers=ADMIN).status_code == 200
        assert client.get("/stats", headers=ADMIN).status_code == 200
        assert client.get("/reports/anything", headers=ADMIN).status_code == 404
        assert client.get("/reports/anything").status_code == 401


def test_password_login_sets_http_only_session(settings: Settings) -> None:
    with make_client(password_settings(settings)) as client:
        assert client.get("/auth/status").json() == {
            "required": True,
            "authenticated": False,
            "method": "password",
            "google": False,
        }

        wrong = client.post("/auth/login", json={"password": "not the password"})
        assert wrong.status_code == 401
        assert "set-cookie" not in wrong.headers

        signed_in = client.post("/auth/login", json={"password": PASSWORD})
        assert signed_in.status_code == 200
        assert signed_in.json()["authenticated"] is True
        cookie = signed_in.headers["set-cookie"]
        assert "HttpOnly" in cookie
        assert "SameSite=lax" in cookie
        assert "Path=/" in cookie

        status = client.get("/auth/status").json()
        assert status["authenticated"] is True
        assert client.post("/analyze", json=OBSERVATIONS).status_code == 200
        assert client.get("/health").json() == {"status": "ok"}

        signed_out = client.post("/auth/logout")
        assert signed_out.status_code == 200
        assert client.get("/auth/status").json()["authenticated"] is False
        assert client.post("/analyze", json=OBSERVATIONS).status_code == 401


def test_production_session_cookie_is_secure(settings: Settings) -> None:
    prod = password_settings(settings).model_copy(update={"env": "prod"})
    with make_client(prod) as client:
        response = client.post("/auth/login", json={"password": PASSWORD})
    assert response.status_code == 200
    cookie = response.headers["set-cookie"]
    assert "Secure" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie


def test_tampered_session_cookie_is_rejected(settings: Settings) -> None:
    with make_client(password_settings(settings)) as client:
        sign_in(client)
        value = client.cookies.get(COOKIE_NAME)
        assert value
        client.cookies.clear()
        assert client.get("/auth/status").json()["authenticated"] is False
        assert client.post("/analyze", json=OBSERVATIONS).status_code == 401
        # An altered signature must not be accepted.
        tampered = client.get("/auth/status", headers={"Cookie": f"{COOKIE_NAME}={value}tampered"})
        assert tampered.json()["authenticated"] is False


def test_cookie_writes_reject_cross_origin(settings: Settings) -> None:
    with make_client(password_settings(settings)) as client:
        sign_in(client)
        denied = client.post(
            "/analyze",
            json=OBSERVATIONS,
            headers={"Origin": "https://evil.example"},
        )
        assert denied.status_code == 403
        assert (
            client.post("/auth/logout", headers={"Origin": "https://evil.example"}).status_code
            == 403
        )
        # Safe reads still answer; only state-changing cookie requests are blocked.
        assert client.get("/health", headers={"Origin": "https://evil.example"}).status_code == 200
        # Bearer automation is not a cookie, so it keeps working cross-origin.
        secured = settings.model_copy(update={"api_key": SecretStr("s3cret")})
        with make_client(secured) as token_client:
            allowed = token_client.post(
                "/analyze",
                json=OBSERVATIONS,
                headers={**ADMIN, "Origin": "https://ci.example"},
            )
            assert allowed.status_code == 200


def test_login_is_rate_limited(settings: Settings) -> None:
    limited = password_settings(settings).model_copy(update={"login_rate_limit": 2})
    with make_client(limited) as client:
        for _ in range(2):
            assert client.post("/auth/login", json={"password": "wrong"}).status_code == 401
        blocked = client.post("/auth/login", json={"password": PASSWORD})
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) >= 1


def test_public_health_hides_internals(settings: Settings) -> None:
    secured = settings.model_copy(update={"api_key": SecretStr("s3cret")})
    with make_client(secured) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/health", headers=ADMIN).json() == {"status": "ok"}


def test_public_image_preview_does_not_persist(
    settings: Settings, monkeypatch, jpeg_bytes: bytes
) -> None:
    enable_fake_vision(monkeypatch)
    secured = settings.model_copy(update={"api_key": SecretStr("s3cret")})
    with make_client(secured) as client:
        # Anonymous image analysis is refused in authenticated deployments.
        preview = client.post(
            "/analyze/image", files={"file": ("frame.jpg", jpeg_bytes, "image/jpeg")}
        )
        assert preview.status_code == 401
        assert client.get("/reports").status_code == 401
        assert client.get("/reports", headers=ADMIN).json() == []

        saved = client.post(
            "/analyze/image",
            files={"file": ("frame.jpg", jpeg_bytes, "image/jpeg")},
            headers=ADMIN,
        )
        assert saved.status_code == 200
        assert saved.json()["saved"] is True
        assert len(client.get("/reports", headers=ADMIN).json()) == len(saved.json()["reports"])


def test_anonymous_preview_opt_in_does_not_persist(
    settings: Settings, monkeypatch, jpeg_bytes: bytes
) -> None:
    enable_fake_vision(monkeypatch)
    secured = settings.model_copy(
        update={"api_key": SecretStr("s3cret"), "allow_anonymous_analyze": True}
    )
    with make_client(secured) as client:
        preview = client.post(
            "/analyze/image", files={"file": ("frame.jpg", jpeg_bytes, "image/jpeg")}
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()["saved"] is False
        assert preview.json()["reports"]
        assert client.get("/reports", headers=ADMIN).json() == []


def test_signed_in_preview_persists(settings: Settings, monkeypatch, jpeg_bytes: bytes) -> None:
    enable_fake_vision(monkeypatch)
    with make_client(password_settings(settings)) as client:
        preview = client.post(
            "/analyze/image", files={"file": ("frame.jpg", jpeg_bytes, "image/jpeg")}
        )
        assert preview.status_code == 401

        sign_in(client)
        saved = client.post(
            "/analyze/image", files={"file": ("frame.jpg", jpeg_bytes, "image/jpeg")}
        )
        assert saved.status_code == 200
        assert saved.json()["saved"] is True
        assert len(client.get("/reports").json()) == len(saved.json()["reports"])


def test_image_preview_is_rate_limited(settings: Settings, monkeypatch, jpeg_bytes: bytes) -> None:
    enable_fake_vision(monkeypatch)
    # Signed-in normal user (open workspace would be admin role, which now
    # has its own higher budget — see test_security_hardening).
    limited = settings.model_copy(update={"analyze_rate_limit": 1})
    with make_client(limited) as client:
        client.cookies.clear()
        reg = client.post(
            "/auth/register",
            json={"email": "limited@example.com", "password": PASSWORD},
        )
        assert reg.status_code == 201, reg.text
        token = reg.cookies.get(COOKIE_NAME) or client.cookies.get(COOKIE_NAME)
        headers = {"Cookie": f"{COOKIE_NAME}={token}"}
        client.cookies.clear()
        first = client.post(
            "/analyze/image",
            files={"file": ("frame.jpg", jpeg_bytes, "image/jpeg")},
            headers=headers,
        )
        assert first.status_code == 200
        second = client.post(
            "/analyze/image",
            files={"file": ("frame.jpg", jpeg_bytes, "image/jpeg")},
            headers=headers,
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
        page = client.get("/app/")
        script = client.get("/app/app.js")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"
    assert page.headers["cache-control"] == "no-cache"
    assert script.headers["cache-control"] == "no-cache"


def test_prod_without_a_credential_warns(settings: Settings, caplog) -> None:
    with caplog.at_level("WARNING"), make_client(settings.model_copy(update={"env": "prod"})):
        pass
    assert "VIGIL_ADMIN_PASSWORD" in caplog.text
    assert "stored data fails closed" in caplog.text
    assert "admin endpoints are unavailable" in caplog.text
    assert "VIGIL_ALLOW_REGISTRATION=false" in caplog.text


def test_blank_env_values_and_comma_origins(monkeypatch) -> None:
    monkeypatch.setenv("VIGIL_API_KEY", "")
    monkeypatch.setenv("VIGIL_ADMIN_PASSWORD", "")
    monkeypatch.setenv("VIGIL_SESSION_SECRET", "")
    monkeypatch.setenv("VIGIL_YOLO_LABEL_MAP", "")
    monkeypatch.setenv("VIGIL_CORS_ORIGINS", "https://a.example, https://b.example")

    config = Settings(_env_file=None)

    assert config.api_key is None
    assert config.admin_password is None
    assert config.session_secret is None
    assert config.yolo_label_map is None
    assert config.cors_origins == ["https://a.example", "https://b.example"]


def test_prod_warns_when_using_offline_adapters(settings: Settings, caplog) -> None:
    offline = password_settings(settings).model_copy(update={"env": "prod"})
    with caplog.at_level("WARNING"), make_client(offline) as client:
        assert client.get("/ready").status_code == 200
    lowered = caplog.text.lower()
    assert "offline responder" in lowered
    assert "hash embedder" in lowered
