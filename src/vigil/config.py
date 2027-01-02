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
    # Add libpq TLS settings to the SQLAlchemy/psycopg connection URL. Required
    # explicitly for PostgreSQL in production (for example "require" or
    # "verify-full" with database_ssl_root_cert).
    database_ssl_mode: (
        Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"] | None
    ) = None
    database_ssl_root_cert: str | None = None
    vector_backend: Literal["memory", "pgvector"] = "memory"
    memory_store_path: Path = Path("data/vector_store.json")

    # --- models ------------------------------------------------------------
    embedding_backend: Literal["hash", "openai"] = "hash"
    embedding_dim: int = 384
    embedding_model: str = "text-embedding-3-small"

    llm_backend: Literal["fake", "openai", "anthropic"] = "fake"
    reasoning_model: str = "gpt-4o"
    fast_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    # Reasoning-heavy providers (for example Meta Muse) can spend thousands
    # of tokens before emitting the JSON answer.
    llm_max_tokens: int = Field(default=6000, ge=256, le=32000)
    chat_max_tokens: int = Field(default=2500, ge=256, le=32000)

    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    # Optional gateways/proxies (Azure-style relays, LiteLLM, vLLM, Ollama).
    openai_base_url: str | None = None
    anthropic_base_url: str | None = None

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
    max_image_pixels: int = Field(default=25_000_000, ge=100_000, le=200_000_000)
    min_image_side: int = Field(default=480, ge=64, le=4096)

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
    # Server-side idle timeout for admin sessions; 0 disables only the idle cap
    # and keeps the absolute auth_session_hours expiry.
    auth_session_idle_minutes: int = Field(default=60, ge=0, le=10_080)
    # Normal users can self-register email/password accounts with isolated
    # analyses. Set false to close public registration.
    allow_registration: bool = True
    # Optional Google OAuth ("Continue with Google"). Enabled only when both
    # values are set. Redirect URI must be allow-listed in the Google console
    # for each environment (local + production URLs differ).
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    google_redirect_uri: str | None = None
    max_upload_mb: int = Field(default=15, ge=1, le=100)
    # Image analysis is the expensive public surface (YOLO + LLM per frame), so
    # it requires a signed-in principal by default. An open local workspace
    # (no credentials, no accounts, env != prod) still counts as signed in.
    # Set true only to restore anonymous previews; the anonymous quota and
    # upload cap below then bound the free compute.
    allow_anonymous_analyze: bool = False
    anonymous_max_upload_mb: int = Field(default=10, ge=1, le=100)
    analyze_timeout_seconds: float = Field(default=120.0, gt=0, le=300)
    analyze_rate_limit: int = Field(default=10, ge=1, le=1000)
    analyze_rate_window_seconds: int = Field(default=3600, ge=1)
    # Administrators (password/bearer/open workspace) get this much higher
    # throughput for testing/operations; everyone else uses analyze_rate_limit.
    analyze_rate_limit_admin: int = Field(default=200, ge=1, le=100000)
    # Policy chat spends tokens when a real provider is configured; cap it per client.
    chat_rate_limit: int = Field(default=30, ge=1, le=1000)
    chat_rate_window_seconds: int = Field(default=300, ge=1)
    # Chat requires a signed-in principal in authenticated deployments
    # (anonymous callers get 401 and the console opens its sign-in dialog).
    # Set true to restore anonymous chat; the chat rate limit still applies.
    allow_anonymous_chat: bool = False
    # When false, only signed-in accounts (normal users or administrators) get
    # model-backed chat replies; with anonymous chat disabled this only
    # matters for the allow_anonymous_chat opt-in, where visitors get
    # grounded answers from the local policy responder.
    chat_visitor_model: bool = True
    # Daily cap per signed-in user (per IP for opted-in anonymous chat);
    # administrators/open workspace are exempt. Bounds token spend per account.
    chat_daily_limit_per_user: int = Field(default=100, ge=1, le=100_000)
    # Failed sign-in attempts only (successful logins are never counted):
    # this many failures per identity within the window locks out further
    # attempts with 429 until the oldest failure ages out.
    login_rate_limit: int = Field(default=5, ge=1, le=100)
    login_rate_window_seconds: int = Field(default=900, ge=1)
    register_rate_limit: int = Field(default=5, ge=1, le=100)
    register_rate_window_seconds: int = Field(default=3600, ge=1)
    search_rate_limit: int = Field(default=120, ge=1, le=10000)
    search_rate_window_seconds: int = Field(default=60, ge=1)
    ingest_rate_limit: int = Field(default=10, ge=1, le=1000)
    ingest_rate_window_seconds: int = Field(default=3600, ge=1)
    # Saved reports per normal-user account; 0 disables the quota. There is
    # no email verification (no mailer is configured), so this plus register
    # throttling bounds throwaway-account abuse.
    report_quota_per_user: int = Field(default=500, ge=0, le=100_000)

    @field_validator(
        "api_key",
        "admin_password",
        "session_secret",
        "google_client_secret",
        "google_client_id",
        "google_redirect_uri",
        "database_ssl_mode",
        "database_ssl_root_cert",
        "yolo_label_map",
        "openai_base_url",
        "anthropic_base_url",
        mode="before",
    )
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
