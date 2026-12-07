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


def test_demo_page_is_served(client: TestClient) -> None:
    response = client.get("/demo/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Vigil" in response.text
    assert "Incident reports" in response.text
    assert 'id="upload"' in response.text
    assert 'id="replace"' in response.text


def test_root_redirects_to_demo(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code in {302, 307}
    assert response.headers["location"] == "/demo/"


def test_demo_assets_are_available(client: TestClient) -> None:
    for path in (
        "/demo/styles.css",
        "/demo/app.js",
        "/demo/favicon.svg",
        "/demo/site-two-workers.jpg",
    ):
        assert client.get(path).status_code == 200, path


def test_demo_can_send_a_bearer_token(client: TestClient) -> None:
    """The page must be usable against a key-protected deployment."""
    page = client.get("/demo/").text
    assert 'id="api-key"' in page
    script = client.get("/demo/app.js").text
    assert "Authorization" in script
    assert "sessionStorage" in script
