from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.engine import make_url

from vigil import __version__
from vigil.api.deps import Services, build_services
from vigil.api.routes import router
from vigil.config import Settings, get_settings
from vigil.llm import LLMClient
from vigil.rag.store import VectorStore

STATIC_DIR = Path(__file__).resolve().parent / "static"
logger = logging.getLogger(__name__)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def content_security_policy(*, docs: bool) -> str:
    """CSP for the console; allow the Swagger CDN only when docs are enabled."""
    cdn = " https://cdn.jsdelivr.net" if docs else ""
    return (
        "default-src 'self'; "
        f"script-src 'self' 'unsafe-inline'{cdn}; "
        f"style-src 'self' 'unsafe-inline'{cdn}; "
        "img-src 'self' data: blob:; "
        "font-src 'self' data:; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "form-action 'self'; "
        "frame-ancestors 'none'"
    )


def _validate_production_database(settings: Settings) -> None:
    """Fail closed when production PostgreSQL has no explicit TLS choice."""
    parsed = make_url(settings.database_url)
    if parsed.get_backend_name() not in {"postgresql", "postgres"}:
        return
    ssl_mode = settings.database_ssl_mode or parsed.query.get("sslmode")
    if not ssl_mode:
        raise RuntimeError(
            "PostgreSQL in production requires explicit TLS: set VIGIL_DATABASE_SSL_MODE "
            "(for example require or verify-full) or add sslmode=require to VIGIL_DATABASE_URL"
        )
    if str(ssl_mode) in {"disable", "allow", "prefer"}:
        logger.warning(
            "VIGIL_ENV=prod with PostgreSQL sslmode=%s: use require/verify-full outside "
            "a private database network",
            ssl_mode,
        )


def create_app(
    settings: Settings | None = None,
    *,
    services: Services | None = None,
    llm: LLMClient | None = None,
    store: VectorStore | None = None,
) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if settings.env == "prod":
            _validate_production_database(settings)
        if settings.env == "prod" and not settings.auth_required:
            logger.warning(
                "VIGIL_ENV=prod but neither VIGIL_ADMIN_PASSWORD nor VIGIL_API_KEY is set: "
                "stored data fails closed and admin endpoints are unavailable; normal "
                "users can only access their own records"
            )
        if settings.env == "prod" and not settings.auth_required and settings.allow_registration:
            logger.warning(
                "VIGIL_ENV=prod without an administrator credential and self-registration "
                "enabled: anyone can create a normal account; set VIGIL_ALLOW_REGISTRATION=false "
                "to close public account creation"
            )
        if (
            settings.env == "prod"
            and settings.admin_password is not None
            and settings.session_secret is None
        ):
            logger.warning(
                "VIGIL_ENV=prod without VIGIL_SESSION_SECRET: session fingerprints use "
                "the salted fallback; set a random session secret"
            )
        if settings.env == "prod" and "*" in settings.cors_origins:
            logger.warning(
                "VIGIL_ENV=prod but VIGIL_CORS_ORIGINS is '*': restricting to same origin"
            )
        if settings.env == "prod" and settings.llm_backend == "fake":
            logger.warning(
                "VIGIL_ENV=prod with VIGIL_LLM_BACKEND=fake: "
                "reports use the deterministic offline responder"
            )
        if settings.env == "prod" and settings.embedding_backend == "hash":
            logger.warning(
                "VIGIL_ENV=prod with VIGIL_EMBEDDING_BACKEND=hash: "
                "retrieval uses the offline hash embedder"
            )
        app.state.services = services or build_services(settings, llm=llm, store=store)
        yield

    # The OpenAPI schema lists every admin route; keep it off the public
    # deployment. Local and test environments still get /docs.
    docs_enabled = settings.env != "prod"
    app = FastAPI(
        title="ClearCite",
        description="Vision-grounded safety compliance copilot",
        version=__version__,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    # Rate limiters are DB-backed (shared across containers/restarts) and
    # built lazily per bucket in routes once services exist; see
    # vigil.api.limits.DbSlidingWindowLimiter.
    app.state.rate_limiters = {}

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """422s without echoing submitted input (emails, passwords, ...).

        Auth endpoints get a single generic message. Other endpoints keep
        FastAPI's field/message shape but with the ``input``/``ctx`` values
        stripped so request bodies never bounce back to the caller.
        """
        if request.url.path.startswith("/auth/"):
            return JSONResponse(status_code=422, content={"detail": "invalid request"})
        errors = [
            {
                "loc": [str(part) for part in error.get("loc", ())],
                "msg": error.get("msg", "invalid value"),
                "type": error.get("type", "value_error"),
            }
            for error in exc.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": errors})

    origins = settings.cors_origins
    if "*" in origins:
        # Same origin only in production; local dev keeps the wildcard.
        origins = [] if settings.env == "prod" else ["*"]
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=False,
            allow_methods=["GET", "HEAD", "POST", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type"],
        )

    app.include_router(router)
    app.mount("/app", StaticFiles(directory=STATIC_DIR, html=True), name="app")

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        response.headers.setdefault(
            "Content-Security-Policy", content_security_policy(docs=docs_enabled)
        )
        if not request.url.path.startswith("/app"):
            response.headers.setdefault("Cache-Control", "no-store")
        else:
            # Static console files keep their ETag/Last-Modified validators but
            # must revalidate after a deployment so browsers never mix an old
            # index.html/app.js/styles.css with a new server.
            response.headers.setdefault("Cache-Control", "no-cache")
        if settings.env == "prod":
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

    @app.get("/demo", include_in_schema=False)
    @app.get("/demo/", include_in_schema=False)
    def legacy_demo(request: Request) -> RedirectResponse:
        target = "/app/"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        return RedirectResponse(target, status_code=308)

    @app.get("/demo/{path:path}", include_in_schema=False)
    def legacy_demo_path(path: str, request: Request) -> RedirectResponse:
        target = f"/app/{path}"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        return RedirectResponse(target, status_code=308)

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/app/")

    return app


app = create_app()
