"""Per-user account isolation, session and privacy contract tests."""

from __future__ import annotations

import hashlib
import json
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from vigil.api.auth import COOKIE_NAME, hash_session_token, verify_password
from vigil.api.main import create_app
from vigil.config import Settings
from vigil.db import UserSessionRow
from vigil.llm.fake import FakeLLM
from vigil.schemas import Detection, FrameObservations

PASSWORD = "correct horse battery staple"
ADMIN_TOKEN = "admin-test-token"
OBSERVATIONS = {
    "camera_id": "cam-test",
    "frame_ref": "frame.jpg",
    "width": 640,
    "height": 480,
    "detections": [],
}
PERSON_OBSERVATIONS = {
    **OBSERVATIONS,
    "detections": [
        {"label": "person", "confidence": 0.91, "bbox": [0.1, 0.1, 0.5, 0.95]},
    ],
}


class StubDetector:
    """One worker without helmet or vest; deterministic across uploads."""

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


class ScriptedChatLLM:
    model = "scripted-chat"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        json_schema=None,
        temperature: float = 0.0,
        max_tokens: int = 1200,
        image_data_url: str | None = None,
    ) -> str:
        self.calls.append(prompt)
        return json.dumps(
            {
                "answer": (
                    "HCS-2.5: where a task risk assessment identifies a dust, fume or airborne "
                    "particulate hazard, every exposed person must wear a face covering or "
                    "respirator. A face covering does not replace the minimum PPE set."
                ),
                "clause_ids": ["HCS-2.5"],
                "follow_up_questions": [],
            }
        )


def build_app(settings: Settings, seeded_store, **updates):
    config = settings.model_copy(update={"login_rate_limit": 100, **updates})
    return create_app(config, llm=FakeLLM(), store=seeded_store)


def enable_vision(monkeypatch) -> None:
    monkeypatch.setattr("vigil.api.routes.yolo_available", lambda: True)
    monkeypatch.setattr("vigil.vision.detector.build_detector", lambda settings: StubDetector())


def cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"{COOKIE_NAME}={token}"}


def register(client: TestClient, email: str, password: str = PASSWORD):
    client.cookies.clear()
    response = client.post("/auth/register", json={"email": email, "password": password})
    assert response.status_code == 201, response.text
    token = response.cookies.get(COOKIE_NAME) or client.cookies.get(COOKIE_NAME)
    client.cookies.clear()
    assert token
    return token, response


def login(client: TestClient, email: str, password: str = PASSWORD, **kwargs):
    client.cookies.clear()
    response = client.post("/auth/login", json={"email": email, "password": password}, **kwargs)
    return response


def upload(client: TestClient, token: str, data: bytes, filename: str = "frame.jpg"):
    return client.post(
        "/analyze/image",
        files={"file": (filename, data, "image/jpeg")},
        headers=cookie(token),
    )


def test_registration_hashes_passwords_and_stores_only_session_hashes(
    settings: Settings, seeded_store
) -> None:
    app = build_app(settings, seeded_store)
    database = settings.database_url.removeprefix("sqlite:///")
    with TestClient(app) as client:
        token, response = register(client, "  Alice@Example.com ")
        assert response.json() == {
            "authenticated": True,
            "role": "user",
            "email": "alice@example.com",
            "expires_in": settings.auth_session_hours * 3600,
        }
        header = response.headers["set-cookie"]
        assert "HttpOnly" in header
        assert "SameSite=lax" in header
        assert "Path=/" in header

        from pathlib import Path

        raw = Path(database).read_bytes()
        assert PASSWORD.encode() not in raw
        assert token.encode() not in raw

        svc = app.state.services
        user = svc.repo.get_user_by_email("alice@example.com")
        assert user is not None
        assert user.password_hash != PASSWORD
        assert user.password_hash.startswith("scrypt$")
        assert verify_password(PASSWORD, user.password_hash)
        assert not verify_password("wrong password", user.password_hash)

        with Session(svc.repo.engine) as session:
            row = session.scalars(select(UserSessionRow)).one()
        assert row.user_id == user.id
        assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
        assert row.revoked_at is None

        assert client.get("/auth/status").json() == {
            "required": True,
            "authenticated": False,
            "method": "account",
            "google": False,
        }
        status = client.get("/auth/status", headers=cookie(token)).json()
        assert status["required"] is True
        assert status["authenticated"] is True
        assert status["role"] == "user"
        assert status["email"] == "alice@example.com"
        assert "password" not in status


def test_user_sessions_respect_expiry_idle_timeout_and_logout(
    settings: Settings, seeded_store
) -> None:
    app = build_app(settings, seeded_store)
    with TestClient(app) as client:
        token, _ = register(client, "alice@example.com")
        svc = app.state.services

        with svc.repo.engine.begin() as connection:
            connection.execute(
                text("UPDATE user_sessions SET expires_at = :past WHERE token_hash = :hash"),
                {"past": int(time.time()) - 1, "hash": hash_session_token(token)},
            )
        assert client.get("/auth/status", headers=cookie(token)).json()["authenticated"] is False
        assert client.get("/reports", headers=cookie(token)).status_code == 401

        signed_in = login(client, "ALICE@example.com")
        assert signed_in.status_code == 200, signed_in.text
        fresh = signed_in.cookies.get(COOKIE_NAME) or client.cookies.get(COOKIE_NAME)
        assert fresh
        client.cookies.clear()

        with svc.repo.engine.begin() as connection:
            connection.execute(
                text("UPDATE user_sessions SET last_seen_at = :past WHERE token_hash = :hash"),
                {"past": int(time.time()) - 4000, "hash": hash_session_token(fresh)},
            )
        assert client.get("/auth/status", headers=cookie(fresh)).json()["authenticated"] is False

        signed_in = login(client, "alice@example.com")
        assert signed_in.status_code == 200
        active = signed_in.cookies.get(COOKIE_NAME) or client.cookies.get(COOKIE_NAME)
        client.cookies.clear()
        assert active
        assert client.get("/reports", headers=cookie(active)).status_code == 200

        signed_out = client.post("/auth/logout", headers=cookie(active))
        assert signed_out.status_code == 200
        assert signed_out.json() == {"authenticated": False}
        assert "Max-Age=0" in signed_out.headers["set-cookie"] or (
            "expires=" in signed_out.headers["set-cookie"].lower()
        )
        assert client.get("/reports", headers=cookie(active)).status_code == 401
        with svc.repo.engine.begin() as connection:
            revoked_at = connection.execute(
                text("SELECT revoked_at FROM user_sessions WHERE token_hash = :hash"),
                {"hash": hash_session_token(active)},
            ).scalar_one()
        assert revoked_at is not None


def test_users_are_isolated_across_uploads_reports_reviews_and_stats(
    settings: Settings, seeded_store, monkeypatch, jpeg_bytes: bytes
) -> None:
    enable_vision(monkeypatch)
    app = build_app(settings, seeded_store, api_key=SecretStr(ADMIN_TOKEN))
    with TestClient(app) as client:
        token_a, _ = register(client, "alice@example.com")
        token_b, _ = register(client, "bob@example.com")

        upload_a = upload(client, token_a, jpeg_bytes, "same-name.jpg")
        assert upload_a.status_code == 200, upload_a.text
        assert upload_a.json()["saved"] is True
        ids_a = [report["event_id"] for report in upload_a.json()["reports"]]
        assert ids_a

        upload_b = upload(client, token_b, jpeg_bytes, "same-name.jpg")
        assert upload_b.status_code == 200, upload_b.text
        assert upload_b.json()["saved"] is True
        ids_b = [report["event_id"] for report in upload_b.json()["reports"]]
        assert ids_b
        assert set(ids_a).isdisjoint(ids_b), "identical filenames must not collide across users"

        repo = app.state.services.repo
        user_a = repo.get_user_by_email("alice@example.com")
        user_b = repo.get_user_by_email("bob@example.com")
        assert user_a is not None and user_b is not None
        with Session(repo.engine) as session:
            owners = {
                row[0]: row[1]
                for row in session.execute(text("SELECT event_id, owner_id FROM events")).all()
            }
        assert all(owners[event_id] == user_a.id for event_id in ids_a)
        assert all(owners[event_id] == user_b.id for event_id in ids_b)

        # A second upload gives Alice a different statistics footprint.
        upload_a2 = upload(client, token_a, jpeg_bytes, "second.jpg")
        assert upload_a2.status_code == 200
        ids_a2 = [report["event_id"] for report in upload_a2.json()["reports"]]
        assert set(ids_a2).isdisjoint(ids_a)

        reports_a = client.get("/reports?limit=200", headers=cookie(token_a))
        reports_b = client.get("/reports?limit=200", headers=cookie(token_b))
        assert reports_a.status_code == 200 and reports_b.status_code == 200
        assert {r["event_id"] for r in reports_a.json()} == set(ids_a) | set(ids_a2)
        assert {r["event_id"] for r in reports_b.json()} == set(ids_b)

        stats_a = client.get("/stats", headers=cookie(token_a)).json()
        stats_b = client.get("/stats", headers=cookie(token_b)).json()
        assert stats_a["reports"] == len(ids_a) + len(ids_a2)
        assert stats_b["reports"] == len(ids_b)

        # Foreign detail and review lookups behave exactly like missing IDs.
        foreign = repo.list_reports(owner_id=user_b.id, all_owners=False)[0].event_id
        assert client.get(f"/reports/{foreign}", headers=cookie(token_a)).status_code == 404
        assert (
            client.post(
                f"/reports/{foreign}/review",
                params={"decision": "approved", "reviewer": "alice@example.com"},
                headers=cookie(token_a),
            ).status_code
            == 404
        )
        assert client.get("/reports/does-not-exist", headers=cookie(token_b)).status_code == 404
        assert all(
            row["event_id"] != foreign
            for row in client.get("/reports?limit=200", headers=cookie(token_a)).json()
        )

        # A normal-user review is attributed to the signed-in account, not the query.
        own = repo.list_reports(owner_id=user_a.id, all_owners=False)[0].event_id
        reviewed = client.post(
            f"/reports/{own}/review",
            params={"decision": "approved", "reviewer": "spoofed@example.com"},
            headers=cookie(token_a),
        )
        assert reviewed.status_code == 200, reviewed.text
        detail = client.get(f"/reports/{own}", headers=cookie(token_a)).json()
        assert detail["report"]["needs_human_review"] is False
        assert len(detail["reviews"]) == 1
        assert detail["reviews"][0]["reviewer"] == "alice@example.com"
        assert detail["reviews"][0]["decision"] == "approved"
        assert repo.reviews_for(own, all_owners=True)[0]["note"] == ""

        foreign_detail = client.get(f"/reports/{foreign}", headers=cookie(token_b)).json()
        assert foreign_detail["reviews"] == []

        # Normal users cannot reach administrator-only endpoints or health internals.
        assert (
            client.post("/analyze", json=OBSERVATIONS, headers=cookie(token_a)).status_code == 403
        )
        assert client.post("/analyze/events", json=[], headers=cookie(token_a)).status_code == 403
        assert client.get("/auth/me", headers=cookie(token_a)).status_code == 403
        health = client.get("/health", headers=cookie(token_a)).json()
        assert "llm_backend" not in health
        assert "database_location" not in health

        # The administrator still sees every account's records.
        admin_reports = client.get(
            "/reports?limit=200", headers={"Authorization": f"Bearer {ADMIN_TOKEN}"}
        ).json()
        admin_ids = {report["event_id"] for report in admin_reports}
        assert set(ids_a) | set(ids_a2) | set(ids_b) <= admin_ids
        admin_stats = client.get(
            "/stats", headers={"Authorization": f"Bearer {ADMIN_TOKEN}"}
        ).json()
        assert admin_stats["reports"] == len(ids_a) + len(ids_a2) + len(ids_b)
        foreign_admin = client.get(
            f"/reports/{foreign}", headers={"Authorization": f"Bearer {ADMIN_TOKEN}"}
        )
        assert foreign_admin.status_code == 200
        assert foreign_admin.json()["report"]["event_id"] == foreign


def test_open_local_workspace_closes_after_the_first_registration(
    settings: Settings, seeded_store
) -> None:
    app = build_app(settings, seeded_store)
    with TestClient(app) as client:
        assert client.get("/auth/status").json() == {
            "required": False,
            "authenticated": True,
            "method": "none",
            "google": False,
        }
        created = client.post("/analyze", json=PERSON_OBSERVATIONS)
        assert created.status_code == 200, created.text
        workspace_ids = {report["event_id"] for report in created.json()}
        assert workspace_ids
        assert workspace_ids <= {report["event_id"] for report in client.get("/reports").json()}

        token_a, _ = register(client, "alice@example.com")
        assert client.get("/auth/status").json() == {
            "required": True,
            "authenticated": False,
            "method": "account",
            "google": False,
        }
        for method, path in (
            ("get", "/reports"),
            ("get", "/stats"),
            ("post", "/analyze"),
        ):
            kwargs = {"json": PERSON_OBSERVATIONS} if method == "post" else {}
            response = getattr(client, method)(path, **kwargs)
            assert response.status_code == 401, (method, path, response.text)

        # The first account does not inherit the open workspace's records.
        own = client.get("/reports", headers=cookie(token_a)).json()
        assert own == []
        assert {report["event_id"] for report in own}.isdisjoint(workspace_ids)

        token_b, _ = register(client, "bob@example.com")
        assert client.get("/reports", headers=cookie(token_b)).json() == []


def test_production_never_opens_a_shared_workspace(settings: Settings, seeded_store) -> None:
    app = build_app(settings, seeded_store, env="prod")
    with TestClient(app) as client:
        assert client.get("/auth/status").json() == {
            "required": True,
            "authenticated": False,
            "method": "account",
            "google": False,
        }
        assert client.get("/reports").status_code == 401
        assert client.get("/stats").status_code == 401
        assert client.get("/auth/me").status_code == 401
        assert client.post("/analyze", json=OBSERVATIONS).status_code == 401
        assert client.post("/analyze/events", json=[]).status_code == 401
        assert client.get("/health").json() == {"status": "ok"}

        token, response = register(client, "prod-user@example.com")
        assert "Secure" in response.headers["set-cookie"]
        assert "HttpOnly" in response.headers["set-cookie"]
        assert client.get("/reports").status_code == 401
        assert client.get("/reports", headers=cookie(token)).json() == []


def test_registration_can_be_disabled(settings: Settings, seeded_store) -> None:
    app = build_app(settings, seeded_store, allow_registration=False)
    with TestClient(app) as client:
        response = client.post(
            "/auth/register",
            json={"email": "closed@example.com", "password": PASSWORD},
        )
    assert response.status_code == 403
    assert app.state.services.repo.user_count() == 0


def test_login_and_registration_reject_cross_origin_and_invalid_credentials(
    settings: Settings, seeded_store
) -> None:
    app = build_app(
        settings,
        seeded_store,
        admin_password=SecretStr("admin-secret-passphrase"),
        session_secret=SecretStr("test-session-secret"),
    )
    with TestClient(app) as client:
        repo = app.state.services.repo

        for origin_headers in (
            {"Origin": "https://evil.example"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            denied = client.post(
                "/auth/register",
                json={"email": "eve@example.com", "password": PASSWORD},
                headers=origin_headers,
            )
            assert denied.status_code == 403
        assert repo.user_count() == 0

        assert (
            client.post(
                "/auth/register", json={"email": "not-an-email", "password": PASSWORD}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/auth/register", json={"email": "short@example.com", "password": "short"}
            ).status_code
            == 422
        )

        token_a, response_a = register(client, "alice@example.com")
        assert response_a.json()["email"] == "alice@example.com"
        duplicate = client.post(
            "/auth/register", json={"email": "ALICE@EXAMPLE.COM", "password": PASSWORD}
        )
        assert duplicate.status_code == 409

        token_b, _ = register(client, "bob@example.com")

        # An email field is always an account login; it never falls through to
        # administrator password login.
        sneaky = client.post(
            "/auth/login",
            json={"email": "   ", "password": "admin-secret-passphrase"},
        )
        assert sneaky.status_code == 422
        assert "set-cookie" not in sneaky.headers

        wrong = login(client, "alice@example.com", "wrong password")
        assert wrong.status_code == 401
        unknown = login(client, "nobody@example.com")
        assert unknown.status_code == 401
        assert wrong.json()["detail"] == unknown.json()["detail"]

        cross_origin = login(
            client,
            "alice@example.com",
            headers={"Origin": "https://evil.example"},
        )
        assert cross_origin.status_code == 403
        assert "set-cookie" not in cross_origin.headers

        # Switching accounts in one browser revokes the previous session cookie.
        switched = login(client, "bob@example.com", headers=cookie(token_a))
        assert switched.status_code == 200, switched.text
        token_b2 = switched.cookies.get(COOKIE_NAME) or client.cookies.get(COOKIE_NAME)
        client.cookies.clear()
        assert token_b2 and token_b2 != token_b
        assert client.get("/reports", headers=cookie(token_a)).status_code == 401
        assert client.get("/reports", headers=cookie(token_b)).status_code == 200
        assert client.get("/reports", headers=cookie(token_b2)).status_code == 200


def test_cookie_backed_user_writes_reject_cross_site_requests(
    settings: Settings, seeded_store, monkeypatch, jpeg_bytes: bytes
) -> None:
    enable_vision(monkeypatch)
    app = build_app(settings, seeded_store)
    with TestClient(app) as client:
        token, _ = register(client, "alice@example.com")
        cross_site = client.post(
            "/analyze/image",
            files={"file": ("frame.jpg", jpeg_bytes, "image/jpeg")},
            headers={**cookie(token), "Origin": "https://evil.example"},
        )
        assert cross_site.status_code == 403
        assert client.get("/reports", headers=cookie(token)).json() == []
        assert (
            client.post(
                "/chat",
                json={"message": "When is a face covering required?"},
                headers={**cookie(token), "Origin": "https://evil.example"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/auth/logout",
                headers={**cookie(token), "Origin": "https://evil.example"},
            ).status_code
            == 403
        )
        # The same writes from the app origin succeed.
        same_origin = upload(client, token, jpeg_bytes)
        assert same_origin.status_code == 200
        assert same_origin.json()["saved"] is True


def test_chat_for_a_signed_in_user_is_model_backed_but_never_persisted(
    settings: Settings, seeded_store
) -> None:
    llm = ScriptedChatLLM()
    config = settings.model_copy(update={"chat_visitor_model": False})
    app = create_app(config, llm=llm, store=seeded_store)
    marker = "private-chat-marker-9f3c"
    with TestClient(app) as client:
        token, _ = register(client, "alice@example.com")

        # Once an account exists, anonymous chat is refused (sign-in required).
        visitor = client.post("/chat", json={"message": "When is a face covering required?"})
        assert visitor.status_code == 401
        assert llm.calls == []

        reply = client.post(
            "/chat",
            json={
                "message": "When is a face covering required?",
                "context": {
                    "frame_ref": f"{marker}.jpg",
                    "description": f"Photo analysis for {marker}",
                },
            },
            headers=cookie(token),
        )
        assert reply.status_code == 200, reply.text
        body = reply.json()
        assert body["mode"] == "model"
        assert body["grounded"] is True
        assert [citation["clause_id"] for citation in body["citations"]] == ["HCS-2.5"]
        assert len(llm.calls) == 1
        assert marker in llm.calls[0]

        from pathlib import Path

        database = Path(settings.database_url.removeprefix("sqlite:///"))
        assert marker.encode() not in database.read_bytes()
        repo = app.state.services.repo
        with Session(repo.engine) as session:
            for table in ("events", "reports", "reviews"):
                count = session.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                assert count == 0, table


def test_repository_refuses_to_overwrite_another_owners_event(
    settings: Settings, seeded_store
) -> None:
    from vigil.vision.events import generate_events

    app = build_app(settings, seeded_store)
    with TestClient(app) as client:
        token_a, _ = register(client, "alice@example.com")
        assert token_a
        repo = app.state.services.repo
        user = repo.get_user_by_email("alice@example.com")
        assert user is not None
        event = generate_events(FrameObservations(**PERSON_OBSERVATIONS))[0]
        repo.save_event(event, owner_id=None)
        with pytest.raises(ValueError, match="different owner"):
            repo.save_event(event, owner_id=user.id)
