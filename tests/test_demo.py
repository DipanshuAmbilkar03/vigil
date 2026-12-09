from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from vigil.api.main import create_app
from vigil.config import Settings


@pytest.fixture
def client(settings: Settings) -> TestClient:
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


def test_app_page_is_served(client: TestClient) -> None:
    page = client.get("/app/")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert "Vigil" in page.text
    assert "Add a site photo" in page.text
    assert "Policy library" in page.text
    assert 'id="upload"' in page.text
    assert 'id="replace"' in page.text
    assert page.text.count('for="file"') >= 2
    assert 'id="session-summary"' in page.text
    assert 'id="theme-toggle"' in page.text
    assert 'id="ingest-dialog"' in page.text
    assert 'id="admin-dialog"' in page.text
    assert 'id="admin-password"' in page.text
    assert 'id="view-system"' not in page.text
    assert 'class="app-statusbar"' not in page.text
    assert "Where your data lives" not in page.text


def test_root_redirects_to_app(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code in {302, 307, 308}
    assert response.headers["location"] == "/app/"


def test_legacy_demo_urls_redirect_to_app(client: TestClient) -> None:
    page = client.get("/demo/", follow_redirects=False)
    assert page.status_code == 308
    assert page.headers["location"] == "/app/"

    sample = client.get("/demo/?sample=1", follow_redirects=False)
    assert sample.headers["location"] == "/app/?sample=1"

    asset = client.get("/demo/app.js", follow_redirects=False)
    assert asset.headers["location"] == "/app/app.js"


def test_app_assets_are_available(client: TestClient) -> None:
    for path in (
        "/app/styles.css",
        "/app/app.js",
        "/app/favicon.svg",
        "/app/site-two-workers.jpg",
        "/app/vendor/tabler/tabler.min.css",
    ):
        assert client.get(path).status_code == 200, path


def test_app_signs_in_with_the_session_cookie(client: TestClient) -> None:
    """The console signs in with a password, not a pasted bearer token."""
    page = client.get("/app/").text
    assert 'id="admin-password"' in page
    assert 'id="admin-signout"' in page
    script = client.get("/app/app.js").text
    assert "/auth/login" in script
    assert 'credentials: "same-origin"' in script
    assert 'set("Authorization"' not in script
    assert "sessionStorage" not in script
