"""Database, session and storage-hardening contract tests."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from vigil.api.auth import COOKIE_NAME, hash_session_token
from vigil.api.main import create_app
from vigil.config import Settings
from vigil.db import AdminSessionRow, effective_database_url
from vigil.llm.fake import FakeLLM
from vigil.rag.store import MemoryVectorStore
from vigil.schemas import ChunkRecord

PASSWORD = "correct horse battery staple"
OBSERVATIONS = {
    "camera_id": "cam-test",
    "frame_ref": "frame.jpg",
    "width": 640,
    "height": 480,
    "detections": [],
}
SAMPLE = Path(__file__).resolve().parents[1] / "data" / "samples" / "north-03-hazard.json"


def secured(settings: Settings, **updates) -> Settings:
    return settings.model_copy(
        update={
            "admin_password": SecretStr(PASSWORD),
            "session_secret": SecretStr("test-session-secret"),
            **updates,
        }
    )


def sign_in(client: TestClient) -> str:
    response = client.post("/auth/login", json={"password": PASSWORD})
    assert response.status_code == 200, response.text
    token = client.cookies.get(COOKIE_NAME)
    assert token
    return token


def sqlite_path(settings: Settings) -> Path:
    database = make_url(settings.database_url).database
    assert database
    return Path(database)


def session_row(client: TestClient, token: str) -> AdminSessionRow:
    svc = client.app.state.services
    with Session(svc.repo.engine) as session:
        return session.scalars(
            select(AdminSessionRow).where(AdminSessionRow.token_hash == hash_session_token(token))
        ).one()


def test_sqlite_file_is_private_and_integrity_pragmas_are_enabled(settings: Settings) -> None:
    path = sqlite_path(settings)
    path.touch(mode=0o644)
    os.chmod(path, 0o644)

    app = create_app(settings)
    with TestClient(app):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        with app.state.services.repo.engine.connect() as connection:
            assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
            assert connection.execute(text("PRAGMA secure_delete")).scalar_one() == 1


def test_deleting_event_cascades_reports_and_reviews(settings: Settings, seeded_store) -> None:
    app = create_app(settings, llm=FakeLLM(), store=seeded_store)
    with TestClient(app) as client:
        reports = client.post("/analyze", json=json.loads(SAMPLE.read_text("utf-8"))).json()
        event_id = reports[0]["event_id"]
        reviewed = client.post(f"/reports/{event_id}/review", params={"decision": "approved"})
        assert reviewed.status_code == 200

        repo = app.state.services.repo
        with repo.engine.begin() as connection:
            connection.execute(
                text("DELETE FROM events WHERE event_id = :event_id"),
                {"event_id": event_id},
            )

        assert repo.get_report(event_id) is None
        with repo.engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT count(*) FROM reviews WHERE event_id = :event_id"),
                    {"event_id": event_id},
                ).scalar_one()
                == 0
            )


def test_login_stores_only_hashed_session_token_and_logout_revokes(settings: Settings) -> None:
    app = create_app(secured(settings))
    db_file = sqlite_path(settings)
    with TestClient(app) as client:
        token = sign_in(client)
        assert token.encode("utf-8") not in db_file.read_bytes()
        row = session_row(client, token)
        assert row.token_hash == hashlib.sha256(token.encode("utf-8")).hexdigest()
        assert row.credential_fingerprint != PASSWORD
        assert row.revoked_at is None

        assert client.post("/auth/logout").status_code == 200
        revoked = session_row(client, token)
        assert revoked.revoked_at is not None
        assert client.get("/auth/status").json()["authenticated"] is False

    # Replaying the old cookie after logout must not authenticate.
    with TestClient(app) as replay:
        cookie = {COOKIE_NAME: token}
        assert (
            replay.get("/auth/status", headers={"Cookie": f"{COOKIE_NAME}={token}"}).json()[
                "authenticated"
            ]
            is False
        )
        assert replay.post("/analyze", json=OBSERVATIONS, headers=cookie).status_code == 401


def test_sessions_respect_absolute_expiry_and_idle_timeout(settings: Settings) -> None:
    idle = secured(settings, auth_session_idle_minutes=1)
    app = create_app(idle)
    with TestClient(app) as client:
        token = sign_in(client)
        svc = app.state.services
        with svc.repo.engine.begin() as connection:
            connection.execute(
                text("UPDATE admin_sessions SET expires_at = :past WHERE token_hash = :token_hash"),
                {"past": int(time.time()) - 1, "token_hash": hash_session_token(token)},
            )
        assert client.get("/auth/status").json()["authenticated"] is False
        assert client.post("/analyze", json=OBSERVATIONS).status_code == 401

        token = sign_in(client)
        with svc.repo.engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE admin_sessions SET last_seen_at = :past WHERE token_hash = :token_hash"
                ),
                {"past": int(time.time()) - 120, "token_hash": hash_session_token(token)},
            )
        assert client.get("/auth/status").json()["authenticated"] is False
        assert client.post("/analyze", json=OBSERVATIONS).status_code == 401


def test_password_rotation_invalidates_existing_sessions(settings: Settings) -> None:
    with TestClient(create_app(secured(settings))) as client:
        token = sign_in(client)

    rotated = secured(
        settings,
        admin_password=SecretStr("a completely different administrator passphrase"),
    )
    with TestClient(create_app(rotated)) as other:
        assert (
            other.get("/auth/status", headers={"Cookie": f"{COOKIE_NAME}={token}"}).json()[
                "authenticated"
            ]
            is False
        )
        assert (
            other.post(
                "/analyze",
                json=OBSERVATIONS,
                headers={"Cookie": f"{COOKIE_NAME}={token}"},
            ).status_code
            == 401
        )


def test_cookie_writes_reject_cross_site_fetch_metadata(settings: Settings) -> None:
    with TestClient(create_app(secured(settings))) as client:
        sign_in(client)
        denied = client.post(
            "/analyze",
            json=OBSERVATIONS,
            headers={"Sec-Fetch-Site": "same-site"},
        )
        assert denied.status_code == 403
        allowed = client.post(
            "/analyze",
            json=OBSERVATIONS,
            headers={"Origin": "http://testserver"},
        )
        assert allowed.status_code == 200


def test_incident_reads_require_admin_session_when_auth_is_configured(
    settings: Settings, seeded_store
) -> None:
    app = create_app(secured(settings), llm=FakeLLM(), store=seeded_store)
    with TestClient(app) as client:
        assert client.get("/reports").status_code == 401
        assert client.get("/stats").status_code == 401
        sign_in(client)
        assert client.get("/reports").status_code == 200
        assert client.get("/stats").status_code == 200


def test_compose_requires_generated_postgres_password() -> None:
    compose = (Path(__file__).resolve().parents[1] / "docker-compose.yml").read_text("utf-8")
    assert "VIGIL_POSTGRES_PASSWORD:?" in compose
    assert "vigil:vigil" not in compose


def test_postgres_ssl_settings_are_applied_without_losing_credentials() -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://vigil:secret@db:5432/vigil",
        database_ssl_mode="verify-full",
        database_ssl_root_cert="/certs/ca.pem",
    )
    url = make_url(effective_database_url(settings))
    assert url.query["sslmode"] == "verify-full"
    assert url.query["sslrootcert"] == "/certs/ca.pem"
    assert url.password == "secret"


def test_production_postgres_requires_an_explicit_tls_choice(settings: Settings) -> None:
    prod = secured(
        settings,
        env="prod",
        database_url="postgresql+psycopg://vigil:secret@db:5432/vigil",
    )
    app = create_app(prod)
    with pytest.raises(RuntimeError, match="TLS"), TestClient(app):
        pass


def test_memory_vector_store_writes_and_reloads_a_private_file(tmp_path: Path) -> None:
    target = tmp_path / "store.json"
    store = MemoryVectorStore(path=target)
    store.upsert(
        [
            ChunkRecord(
                chunk_id="chunk-1",
                clause_id="HCS-1.1",
                title="Test clause",
                text="Test policy text.",
                source="test.md",
            )
        ],
        np.zeros((1, 4), dtype=np.float32),
    )
    assert stat.S_IMODE(target.stat().st_mode) == 0o600

    os.chmod(target, 0o644)
    MemoryVectorStore(path=target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
