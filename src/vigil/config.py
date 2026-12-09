"""Application configuration. All settings are env-overridable with the VIGIL_ prefix."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VIGIL_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    app_name: str = "vigil"
    env: Literal["dev", "test", "prod"] = "dev"

    # --- persistence -------------------------------------------------------
    database_url: str = "sqlite:///./vigil.db"
    vector_backend: Literal["memory", "pgvector"] = "memory"
    memory_store_path: Path = Path("data/vector_store.json")

    # --- models ------------------------------------------------------------
    embedding_backend: Literal["hash", "openai"] = "hash"
    embedding_dim: int = 384
    embedding_model: str = "text-embedding-3-small"

    llm_backend: Literal["fake", "openai", "anthropic"] = "fake"
    reasoning_model: str = "gpt-4o"
    fast_model: str = "gpt-4o-mini"

    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None

    # --- retrieval / agent -------------------------------------------------
    retrieve_k: int = Field(default=12, ge=1, le=100)
    final_k: int = Field(default=5, ge=1, le=20)
    rrf_k: int = Field(default=60, ge=1)
    reranker: str = "lexical"
    confidence_threshold: float = Field(default=0.6, ge=0.0, le=1.0)
    max_assess_retries: int = Field(default=1, ge=0, le=3)

    # --- vision ------------------------------------------------------------
    yolo_model: str = "yolo11n.pt"
    yolo_label_map: Path | None = None
    ppe_iou_threshold: float = 0.30
    detection_confidence: float = 0.35

    # --- serving -----------------------------------------------------------
    # JSON list or comma-separated. `*` is fine for local dev; set explicit
    # origins in production.
    cors_origins: Annotated[list[str], NoDecode] = ["*"]
    # When set, every admin route requires a bearer token or an admin session.
    # Public visitors can still upload photos and see non-persisting previews.
    api_key: SecretStr | None = None
    admin_password: SecretStr | None = None
    session_secret: SecretStr | None = None
    auth_session_hours: int = Field(default=8, ge=1, le=168)
    max_upload_mb: int = Field(default=15, ge=1, le=100)
    # CPU-bound image previews are cheap to spam, so cap them per client.
    analyze_rate_limit: int = Field(default=60, ge=1, le=1000)
    analyze_rate_window_seconds: int = Field(default=300, ge=1)
    login_rate_limit: int = Field(default=10, ge=1, le=100)
    login_rate_window_seconds: int = Field(default=900, ge=1)

    @field_validator("api_key", "admin_password", "session_secret", "yolo_label_map", mode="before")
    @classmethod
    def _blank_is_none(cls, value: Any) -> Any:
        # docker compose passes unset env vars as ""; treat that as "not set".
        return None if value in ("", None) else value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_origins(cls, value: Any) -> Any:
        if isinstance(value, str):
            raw = value.strip()
            if raw.startswith("["):
                return json.loads(raw)
            return [item.strip() for item in raw.split(",") if item.strip()]
        return value

    @property
    def auth_required(self) -> bool:
        """True when at least one admin credential is configured."""
        return self.admin_password is not None or self.api_key is not None

    @property
    def policies_dir(self) -> Path:
        return Path("data/policies")


@lru_cache
def get_settings() -> Settings:
    return Settings()
