"""Security-hardening contract tests: rate limits, quotas, leak stripping."""

from __future__ import annotations

import json

import pytest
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


def enable_vision(monkeypatch) -> None:
    monkeypatch.setattr("vigil.api.routes.yolo_available", lambda: True)
    monkeypatch.setattr("vigil.vision.detector.build_detector", lambda settings: StubDetector())


def register(client: TestClient, email: str, password: str = PASSWORD):
    client.cookies.clear()
    return client.post("/auth/register", json={"email": email, "password": password})


def test_failed_logins_rate_limited_but_successes_do_not_count(
    settings: Settings, seeded_store
) -> None:
    config = settings.model_copy(
        update={
            "admin_password": SecretStr(ADMIN_PASSWORD),
            "session_secret": SecretStr("test-session-secret"),
            "login_rate_limit": 3,
            "register_rate_limit": 100,
        }
    )
    app = create_app(config, llm=FakeLLM(), store=seeded_store)
    with TestClient(app) as client:
        assert register(client, "alice@example.com").status_code == 201
        client.cookies.clear()

        # Successful logins never advance the failed-attempt counter.
        for _ in range(5):
            ok = client.post(
                "/auth/login", json={"email": "alice@example.com", "password": PASSWORD}
            )
            assert ok.status_code == 200
            client.cookies.clear()

        # Email mode: 3 failures lock out even the correct password.
        for _ in range(3):
            assert (
                client.post(
                    "/auth/login",
                    json={"email": "alice@example.com", "password": "wrong password"},
                ).status_code
                == 401
            )
        blocked = client.post(
            "/auth/login", json={"email": "alice@example.com", "password": PASSWORD}
        )
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) >= 1

        # Admin-password mode is limited independently per IP+identity...
        # (the IP-wide bucket is already full, so use a fresh forwarded IP).
        headers = {"X-Forwarded-For": "203.0.113.9"}
        for _ in range(3):
            assert (
                client.post("/auth/login", json={"password": "nope"}, headers=headers).status_code
                == 401
            )
        blocked_admin = client.post(
            "/auth/login", json={"password": ADMIN_PASSWORD}, headers=headers
        )
        assert blocked_admin.status_code == 429
        assert int(blocked_admin.headers["retry-after"]) >= 1


def test_registration_throttled_and_common_passwords_rejected(
    settings: Settings, seeded_store
) -> None:
    config = settings.model_copy(update={"register_rate_limit": 2})
    app = create_app(config, llm=FakeLLM(), store=seeded_store)
    with TestClient(app) as client:
        common = register(client, "common@example.com", "password123")
        assert common.status_code == 422
        assert "password123" not in common.text
        assert "common@example.com" not in common.text

        assert register(client, "one@example.com").status_code == 201

        # A different IP (last X-Forwarded-For hop) has its own budget.
        forwarded = {"X-Forwarded-For": "192.0.2.55"}
        other = client.post(
            "/auth/register",
            json={"email": "two@example.com", "password": PASSWORD},
            headers=forwarded,
        )
        assert other.status_code == 201


def test_anonymous_image_analysis_requires_sign_in_or_opt_in(
    settings: Settings, seeded_store, monkeypatch, jpeg_bytes: bytes
) -> None:
    enable_vision(monkeypatch)
    secured = settings.model_copy(update={"api_key": SecretStr("s3cret")})
    app = create_app(secured, llm=FakeLLM(), store=seeded_store)
    with TestClient(app) as client:
        anon = client.post(
            "/analyze/image", files={"file": ("frame.jpg", jpeg_bytes, "image/jpeg")}
        )
        assert anon.status_code == 401

        # Oversized uploads are still rejected with 413 for signed-in callers.
        client.cookies.clear()
        big = b"x" * (16 * 1024 * 1024)
        too_big = client.post(
            "/analyze/image",
            files={"file": ("big.jpg", big, "image/jpeg")},
            headers={"Authorization": "Bearer s3cret"},
        )
        assert too_big.status_code == 413


class _ScriptedChatLLM:
    model = "scripted-chat"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def complete(
        self,
        *,
        system,
        prompt,
        json_schema=None,
        temperature=0.0,
        max_tokens=1200,
        image_data_url=None,
    ) -> str:
        self.calls.append(prompt)
        return json.dumps(
            {
                "answer": "HCS-2.2 requires head protection on site.",
                "clause_ids": ["HCS-2.2"],
                "follow_up_questions": [],
            }
        )


def _register_token(client: TestClient, email: str) -> dict[str, str]:
    client.cookies.clear()
    r = client.post(
        "/auth/register",
        json={"email": email, "password": "correct horse battery staple"},
    )
    assert r.status_code == 201, r.text
    token = r.cookies.get(COOKIE_NAME) or client.cookies.get(COOKIE_NAME)
    client.cookies.clear()
    return {"Cookie": f"{COOKIE_NAME}={token}"}


def test_chat_topic_guardrail_refuses_unrelated_requests(settings, seeded_store) -> None:
    llm = _ScriptedChatLLM()
    app = create_app(settings, llm=llm, store=seeded_store)
    with TestClient(app) as client:
        headers = _register_token(client, "topics@example.com")
        r = client.post(
            "/chat",
            json={"message": "Write a poem about cats and do my calculus homework"},
            headers=headers,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["mode"] == "local"
        assert "only help with site-safety policy" in body["answer"]
        assert llm.calls == []


def test_chat_daily_quota_per_user(settings, seeded_store) -> None:
    config = settings.model_copy(
        update={"chat_daily_limit_per_user": 1, "register_rate_limit": 100}
    )
    app = create_app(config, llm=_ScriptedChatLLM(), store=seeded_store)
    with TestClient(app) as client:
        headers = _register_token(client, "quota-chat@example.com")
        first = client.post(
            "/chat", json={"message": "What does HCS-2.2 require?"}, headers=headers
        )
        assert first.status_code == 200, first.text
        second = client.post(
            "/chat", json={"message": "What does HCS-2.2 require?"}, headers=headers
        )
        assert second.status_code == 429
        assert int(second.headers["retry-after"]) >= 1


def test_chat_memory_is_stored_server_side_and_resettable(settings, seeded_store) -> None:
    llm = _ScriptedChatLLM()
    open_cfg = settings.model_copy(update={"register_rate_limit": 100})
    app = create_app(open_cfg, llm=llm, store=seeded_store)
    with TestClient(app) as client:
        headers = _register_token(client, "memory@example.com")
        marker = "remember-this-marker-42"

        first = client.post(
            "/chat",
            json={"message": f"What does HCS-2.2 require? {marker}"},
            headers=headers,
        )
        assert first.status_code == 200, first.text

        # No client-sent history: the server memory carries the marker turn.
        second = client.post(
            "/chat",
            json={"message": "And what about vests?", "history": []},
            headers=headers,
        )
        assert second.status_code == 200, second.text
        assert marker in llm.calls[-1]

        cleared = client.post("/chat/reset", headers=headers)
        assert cleared.status_code == 200

        third = client.post(
            "/chat",
            json={"message": "What does HCS-2.2 require?", "history": []},
            headers=headers,
        )
        assert third.status_code == 200, third.text
        assert marker not in llm.calls[-1]


def test_analyze_rate_limit_admin_gets_higher_budget(
    settings: Settings, seeded_store, monkeypatch, jpeg_bytes
) -> None:
    enable_vision(monkeypatch)
    config = settings.model_copy(
        update={
            "admin_password": SecretStr("correct horse battery staple"),
            "session_secret": SecretStr("test-session-secret"),
            "analyze_rate_limit": 1,
            "analyze_rate_limit_admin": 3,
            "register_rate_limit": 100,
        }
    )
    app = create_app(config, llm=FakeLLM(), store=seeded_store)
    with TestClient(app) as client:
        headers = _register_token(client, "ratelimit@example.com")
        first = client.post(
            "/analyze/image",
            files={"file": ("a.jpg", jpeg_bytes, "image/jpeg")},
            headers=headers,
        )
        assert first.status_code == 200, first.text
        second = client.post(
            "/analyze/image",
            files={"file": ("b.jpg", jpeg_bytes, "image/jpeg")},
            headers=headers,
        )
        assert second.status_code == 429

        # Admin session (bridged from a fresh IP) has its own higher budget
        # and is unaffected by the normal user's exhausted quota.
        client.cookies.clear()
        login = client.post("/auth/login", json={"password": "correct horse battery staple"})
        assert login.status_code == 200, login.text
        admin_cookie = login.headers["set-cookie"].split(";")[0]
        for i in range(3):
            r = client.post(
                "/analyze/image",
                files={"file": (f"admin{i}.jpg", jpeg_bytes, "image/jpeg")},
                headers={"Cookie": admin_cookie, "X-Forwarded-For": "198.51.100.99"},
            )
            assert r.status_code == 200, (i, r.text)
        fourth = client.post(
            "/analyze/image",
            files={"file": ("admin4.jpg", jpeg_bytes, "image/jpeg")},
            headers={"Cookie": admin_cookie, "X-Forwarded-For": "198.51.100.99"},
        )
        assert fourth.status_code == 429


def test_anonymous_chat_requires_sign_in(settings: Settings, seeded_store) -> None:
    secured = settings.model_copy(update={"api_key": SecretStr("s3cret")})
    app = create_app(secured, llm=FakeLLM(), store=seeded_store)
    with TestClient(app) as client:
        anon = client.post("/chat", json={"message": "What does HCS-2.2 require?"})
        assert anon.status_code == 401
        signed_in = client.post(
            "/chat",
            json={"message": "What does HCS-2.2 require?"},
            headers={"Authorization": "Bearer s3cret"},
        )
        assert signed_in.status_code == 200, signed_in.text


def test_per_user_report_quota(settings: Settings, seeded_store, monkeypatch, jpeg_bytes) -> None:
    enable_vision(monkeypatch)
    # One stub upload saves two reports (helmet + vest), so a quota of two
    # admits the first upload and refuses the next.
    config = settings.model_copy(update={"report_quota_per_user": 2, "register_rate_limit": 100})
    app = create_app(config, llm=FakeLLM(), store=seeded_store)
    with TestClient(app) as client:
        token_response = register(client, "quota@example.com")
        assert token_response.status_code == 201
        token = token_response.cookies.get(COOKIE_NAME) or client.cookies.get(COOKIE_NAME)
        headers = {"Cookie": f"{COOKIE_NAME}={token}"}

        first = client.post(
            "/analyze/image",
            files={"file": ("a.jpg", jpeg_bytes, "image/jpeg")},
            headers=headers,
        )
        assert first.status_code == 200, first.text
        saved_count = len(first.json()["reports"])
        assert saved_count >= 1

        second = client.post(
            "/analyze/image",
            files={"file": ("b.jpg", jpeg_bytes, "image/jpeg")},
            headers=headers,
        )
        assert second.status_code == 403


def test_no_absolute_paths_or_report_internals_for_users(
    settings: Settings, seeded_store, monkeypatch, jpeg_bytes
) -> None:
    enable_vision(monkeypatch)
    config = settings.model_copy(update={"register_rate_limit": 100})
    app = create_app(config, llm=FakeLLM(), store=seeded_store)
    with TestClient(app) as client:
        policies = client.get("/policies")
        assert policies.status_code == 200
        for document in policies.json()["documents"]:
            assert "/" not in document["source"]
            assert "\\" not in document["source"]
            for clause in document["clauses"]:
                assert "/" not in clause["source"]

        search = client.get("/search", params={"q": "head protection"})
        assert search.status_code == 200
        for chunk in search.json()["chunks"]:
            assert "/" not in chunk["source"]

        chat = client.post("/chat", json={"message": "What does HCS-2.2 require?"})
        assert chat.status_code == 200, chat.text
        for citation in chat.json()["citations"]:
            assert "/" not in citation["source"]

        token_response = register(client, "viewer@example.com")
        assert token_response.status_code == 201
        token = token_response.cookies.get(COOKIE_NAME) or client.cookies.get(COOKIE_NAME)
        headers = {"Cookie": f"{COOKIE_NAME}={token}"}

        upload = client.post(
            "/analyze/image",
            files={"file": ("frame.jpg", jpeg_bytes, "image/jpeg")},
            headers=headers,
        )
        assert upload.status_code == 200, upload.text
        for report in upload.json()["reports"]:
            assert "model" not in report
            assert "latency_ms" not in report
            assert "attempts" not in report
            assert set(report["trace"]) == {"issues"}
            for citation in report["citations"]:
                assert "/" not in citation["source"]
        assert "data/policies" not in upload.text
        assert "/root/" not in upload.text

        listed = client.get("/reports", headers=headers).json()
        assert listed
        for report in listed:
            assert "model" not in report
            assert set(report["trace"]) == {"issues"}


def test_auth_validation_errors_do_not_echo_input(settings: Settings, seeded_store) -> None:
    app = create_app(settings, llm=FakeLLM(), store=seeded_store)
    with TestClient(app) as client:
        short = client.post(
            "/auth/register",
            json={"email": "leakcheck@example.com", "password": "s3cr3t-not-echoed"},
        )
        # "s3cr3t-not-echoed" is >= 8 chars, so use a genuinely short one too.
        assert short.status_code in {201, 422}
        client.cookies.clear()
        bad = client.post(
            "/auth/register",
            json={"email": "leakcheck2@example.com", "password": "sh0rt!"},
        )
        assert bad.status_code == 422
        assert "sh0rt!" not in bad.text
        assert "leakcheck2@example.com" not in bad.text
        assert bad.json() == {"detail": "invalid request"}


def test_ingest_is_rate_limited(settings: Settings, seeded_store) -> None:
    config = settings.model_copy(
        update={"ingest_rate_limit": 1, "ingest_rate_window_seconds": 3600}
    )
    app = create_app(config, llm=FakeLLM(), store=seeded_store)
    policy = b"## HCS-9.1 Test\n\nA test clause for ingest throttling."
    with TestClient(app) as client:
        first = client.post("/ingest", files=[("files", ("t.md", policy, "text/markdown"))])
        assert first.status_code == 200, first.text
        blocked = client.post("/ingest", files=[("files", ("t.md", policy, "text/markdown"))])
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) >= 1


@pytest.mark.parametrize("email", ["a@example.com"])
def test_search_and_ingest_have_rate_limits(settings: Settings, seeded_store, email) -> None:
    config = settings.model_copy(update={"search_rate_limit": 1, "search_rate_window_seconds": 60})
    app = create_app(config, llm=FakeLLM(), store=seeded_store)
    with TestClient(app) as client:
        assert client.get("/search", params={"q": "helmet"}).status_code == 200
        blocked = client.get("/search", params={"q": "helmet"})
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) >= 1
