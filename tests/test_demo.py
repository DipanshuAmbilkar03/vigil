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
    response = client.get("/app/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Vigil" in response.text
    assert "Add a site photo" in response.text
    assert "Where your data lives" in response.text
    assert 'id="upload"' in response.text
    assert 'id="replace"' in response.text
    assert 'id="command-trigger"' in response.text
    assert 'id="theme-toggle"' in response.text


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


def test_app_can_send_a_bearer_token(client: TestClient) -> None:
    """The page must be usable against a key-protected deployment."""
    page = client.get("/app/").text
    assert 'id="api-key"' in page
    script = client.get("/app/app.js").text
    assert "Authorization" in script
    assert "sessionStorage" in script
