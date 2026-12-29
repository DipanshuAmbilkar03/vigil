"""Google OAuth: disabled-by-default, PKCE login, callback linking/creation."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient
from pydantic import SecretStr

from vigil.api.auth import COOKIE_NAME
from vigil.api.main import create_app
from vigil.config import Settings
from vigil.llm.fake import FakeLLM

GOOGLE = {
    "google_client_id": "test-client-id",
    "google_client_secret": SecretStr("test-client-secret"),
}


def google_app(settings: Settings, seeded_store, **updates):
    config = settings.model_copy(update={**GOOGLE, "register_rate_limit": 100, **updates})
    return create_app(config, llm=FakeLLM(), store=seeded_store)


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def fake_google(monkeypatch, *, sub="google-sub-1", email="guser@example.com", verified=True):
    def fake_post(url, data=None, timeout=None):
        assert url == "https://oauth2.googleapis.com/token"
        assert data["grant_type"] == "authorization_code"
        assert data["code_verifier"]
        return FakeResponse({"access_token": "tok-123"})

    def fake_get(url, params=None, headers=None, timeout=None):
        assert url == "https://oauth2.googleapis.com/tokeninfo"
        assert params == {"access_token": "tok-123"}
        return FakeResponse(
            {
                "sub": sub,
                "email": email,
                "email_verified": verified,
                "aud": "test-client-id",
            }
        )

    monkeypatch.setattr("vigil.api.routes.httpx.post", fake_post)
    monkeypatch.setattr("vigil.api.routes.httpx.get", fake_get)


def start_login(client: TestClient):
    r = client.get("/auth/google/login", follow_redirects=False)
    assert r.status_code == 302, r.text
    params = parse_qs(urlparse(r.headers["location"]).query)
    return r, params


def test_google_disabled_by_default(settings, seeded_store) -> None:
    app = create_app(settings, llm=FakeLLM(), store=seeded_store)
    with TestClient(app) as client:
        assert client.get("/auth/status").json()["google"] is False
        assert client.get("/auth/google/login", follow_redirects=False).status_code == 404


def test_google_login_redirects_with_pkce_and_state(settings, seeded_store) -> None:
    app = google_app(settings, seeded_store)
    with TestClient(app) as client:
        assert client.get("/auth/status").json()["google"] is True
        r, params = start_login(client)
        assert r.headers["location"].startswith("https://accounts.google.com/o/oauth2/v2/auth?")
        assert params["client_id"] == ["test-client-id"]
        assert params["response_type"] == ["code"]
        assert params["code_challenge_method"] == ["S256"]
        assert params["state"]
        cookies = r.headers.get_list("set-cookie")
        assert any("vigil_oauth_state=" in c for c in cookies)


def test_google_callback_creates_user_and_signs_in(settings, seeded_store, monkeypatch) -> None:
    fake_google(monkeypatch)
    app = google_app(settings, seeded_store)
    with TestClient(app) as client:
        _, params = start_login(client)
        state = params["state"][0]
        r = client.get(f"/auth/google/callback?code=abc&state={state}", follow_redirects=False)
        assert r.status_code == 302, r.text
        assert r.headers["location"] == "/app/#analyze"
        assert r.cookies.get(COOKIE_NAME)

        repo = app.state.services.repo
        user = repo.get_user_by_google_sub("google-sub-1")
        assert user is not None
        assert user.email == "guser@example.com"
        assert repo.user_count() == 1

        # Second sign-in links to the same account (no duplicate).
        client.cookies.clear()
        _, params2 = start_login(client)
        r2 = client.get(
            f"/auth/google/callback?code=abc&state={params2['state'][0]}",
            follow_redirects=False,
        )
        assert r2.status_code == 302
        assert repo.user_count() == 1

        # Password sign-in cannot work for an OAuth-only account.
        client.cookies.clear()
        bad = client.post(
            "/auth/login", json={"email": "guser@example.com", "password": "whatever123"}
        )
        assert bad.status_code == 401


def test_google_callback_rejects_bad_state_and_unverified_email(
    settings, seeded_store, monkeypatch
) -> None:
    fake_google(monkeypatch, verified=False)
    app = google_app(settings, seeded_store)
    with TestClient(app) as client:
        _, params = start_login(client)
        bad_state = client.get("/auth/google/callback?code=abc&state=wrong", follow_redirects=False)
        assert bad_state.headers["location"] == "/app/?auth_error=google#analyze"

        unverified = client.get(
            f"/auth/google/callback?code=abc&state={params['state'][0]}",
            follow_redirects=False,
        )
        assert unverified.headers["location"] == "/app/?auth_error=google#analyze"
        assert app.state.services.repo.user_count() == 0


def test_google_callback_links_existing_email_account(settings, seeded_store, monkeypatch) -> None:
    fake_google(monkeypatch)
    app = google_app(settings, seeded_store)
    with TestClient(app) as client:
        client.cookies.clear()
        reg = client.post(
            "/auth/register",
            json={"email": "guser@example.com", "password": "correct horse battery staple"},
        )
        assert reg.status_code == 201, reg.text
        client.cookies.clear()

        _, params = start_login(client)
        r = client.get(
            f"/auth/google/callback?code=abc&state={params['state'][0]}",
            follow_redirects=False,
        )
        assert r.status_code == 302
        repo = app.state.services.repo
        assert repo.user_count() == 1
        assert repo.get_user_by_google_sub("google-sub-1") is not None
