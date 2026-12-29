"""Admin monitoring: access control, activity recording, user summaries."""

from __future__ import annotations

from fastapi.testclient import TestClient
from pydantic import SecretStr

from vigil.api.auth import COOKIE_NAME
from vigil.api.main import create_app
from vigil.config import Settings
from vigil.llm.fake import FakeLLM
from vigil.schemas import Detection, FrameObservations

PASSWORD = "correct horse battery staple"
ADMIN_PASSWORD = "correct horse battery staple"


class StubDetector:
    def detect(self, image, *, camera_id="upload", frame_ref="upload", zones=None):
        return FrameObservations(
            camera_id=camera_id,
            frame_ref=frame_ref,
            width=640,
            height=480,
            detections=[Detection(label="person", confidence=0.91, bbox=(0.1, 0.1, 0.5, 0.95))],
        )


def build_app(settings: Settings, seeded_store, **updates):
    config = settings.model_copy(
        update={
            "admin_password": SecretStr(ADMIN_PASSWORD),
            "session_secret": SecretStr("test-session-secret"),
            "login_rate_limit": 100,
            "register_rate_limit": 100,
            **updates,
        }
    )
    return create_app(config, llm=FakeLLM(), store=seeded_store)


def enable_vision(monkeypatch) -> None:
    monkeypatch.setattr("vigil.api.routes.yolo_available", lambda: True)
    monkeypatch.setattr("vigil.vision.detector.build_detector", lambda settings: StubDetector())


def cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"{COOKIE_NAME}={token}"}


def register(client: TestClient, email: str) -> str:
    client.cookies.clear()
    r = client.post("/auth/register", json={"email": email, "password": PASSWORD})
    assert r.status_code == 201, r.text
    token = r.cookies.get(COOKIE_NAME) or client.cookies.get(COOKIE_NAME)
    client.cookies.clear()
    assert token
    return token


def admin_token(client: TestClient) -> str:
    client.cookies.clear()
    r = client.post("/auth/login", json={"password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    token = r.cookies.get(COOKIE_NAME) or client.cookies.get(COOKIE_NAME)
    client.cookies.clear()
    assert token
    return token


def test_admin_monitoring_requires_admin(settings, seeded_store) -> None:
    app = build_app(settings, seeded_store)
    with TestClient(app) as client:
        assert client.get("/admin/users").status_code == 401
        assert client.get("/admin/activity").status_code == 401

        user_token = register(client, "alice@example.com")
        assert client.get("/admin/users", headers=cookie(user_token)).status_code == 403
        assert client.get("/admin/activity", headers=cookie(user_token)).status_code == 403

        token = admin_token(client)
        users = client.get("/admin/users", headers=cookie(token))
        assert users.status_code == 200, users.text
        emails = [u["email"] for u in users.json()["users"]]
        assert "alice@example.com" in emails

        activity = client.get("/admin/activity", headers=cookie(token)).json()["activity"]
        kinds = {row["kind"] for row in activity}
        assert {"register", "login"} <= kinds


def test_activity_records_failures_uploads_chat_and_reviews(
    settings, seeded_store, monkeypatch, jpeg_bytes
) -> None:
    enable_vision(monkeypatch)
    app = build_app(settings, seeded_store)
    with TestClient(app) as client:
        user_token = register(client, "bob@example.com")

        client.cookies.clear()
        failed = client.post(
            "/auth/login", json={"email": "bob@example.com", "password": "wrong password"}
        )
        assert failed.status_code == 401

        upload = client.post(
            "/analyze/image",
            files={"file": ("frame.jpg", jpeg_bytes, "image/jpeg")},
            headers=cookie(user_token),
        )
        assert upload.status_code == 200, upload.text
        event_id = upload.json()["reports"][0]["event_id"]

        chat = client.post(
            "/chat",
            json={"message": "What does HCS-2.2 require?"},
            headers=cookie(user_token),
        )
        assert chat.status_code == 200, chat.text

        reviewed = client.post(
            f"/reports/{event_id}/review",
            params={"decision": "approved"},
            headers=cookie(user_token),
        )
        assert reviewed.status_code == 200, reviewed.text

        token = admin_token(client)
        activity = client.get("/admin/activity?limit=200", headers=cookie(token)).json()["activity"]
        kinds = [row["kind"] for row in activity]
        for expected in ("login_failed", "analyze", "chat", "review"):
            assert expected in kinds, kinds
        bob_rows = [row for row in activity if row["actor"] == "bob@example.com"]
        assert {"analyze", "chat", "review"} <= {row["kind"] for row in bob_rows}

        failed_only = client.get("/admin/activity?kind=login_failed", headers=cookie(token)).json()[
            "activity"
        ]
        assert failed_only and all(row["kind"] == "login_failed" for row in failed_only)


def test_admin_user_detail_includes_reports_activity_and_chats(
    settings, seeded_store, monkeypatch, jpeg_bytes
) -> None:
    enable_vision(monkeypatch)
    app = build_app(settings, seeded_store)
    with TestClient(app) as client:
        user_token = register(client, "carol@example.com")
        user_id = app.state.services.repo.get_user_by_email("carol@example.com").id

        upload = client.post(
            "/analyze/image",
            files={"file": ("frame.jpg", jpeg_bytes, "image/jpeg")},
            headers=cookie(user_token),
        )
        assert upload.status_code == 200, upload.text
        chat = client.post(
            "/chat",
            json={"message": "What does HCS-2.2 require?"},
            headers=cookie(user_token),
        )
        assert chat.status_code == 200, chat.text

        token = admin_token(client)
        # Normal users cannot read another user's monitoring detail.
        assert client.get(f"/admin/users/{user_id}", headers=cookie(user_token)).status_code == 403
        assert client.get("/admin/users/9999", headers=cookie(token)).status_code == 404

        detail = client.get(f"/admin/users/{user_id}", headers=cookie(token))
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert body["user"]["email"] == "carol@example.com"
        assert body["user"]["reports"] >= 1
        assert body["reports"]
        assert body["chats"]
        assert body["activity"]

        summaries = client.get("/admin/users", headers=cookie(token)).json()["users"]
        carol = next(u for u in summaries if u["email"] == "carol@example.com")
        assert carol["chats"] >= 2
        assert carol["last_activity_at"] is not None
