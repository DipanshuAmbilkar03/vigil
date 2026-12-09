from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from vigil import __version__
from vigil.api.deps import Services, build_services
from vigil.api.limits import SlidingWindowLimiter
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
        if settings.env == "prod" and not settings.auth_required:
            logger.warning(
                "VIGIL_ENV=prod but neither VIGIL_ADMIN_PASSWORD nor VIGIL_API_KEY is set: "
                "admin endpoints are public"
            )
        if settings.env == "prod" and "*" in settings.cors_origins:
            logger.warning(
                "VIGIL_ENV=prod but VIGIL_CORS_ORIGINS is '*': restricting to same origin"
            )
        app.state.services = services or build_services(settings, llm=llm, store=store)
        yield

    # The OpenAPI schema lists every admin route; keep it off the public
    # deployment. Local and test environments still get /docs.
    docs_enabled = settings.env != "prod"
    app = FastAPI(
        title="Vigil",
        description="Vision-grounded safety compliance copilot",
        version=__version__,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.analyze_limiter = SlidingWindowLimiter(
        settings.analyze_rate_limit, settings.analyze_rate_window_seconds
    )
    app.state.login_limiter = SlidingWindowLimiter(
        settings.login_rate_limit, settings.login_rate_window_seconds
    )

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
