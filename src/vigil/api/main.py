from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from vigil import __version__
from vigil.api.deps import Services, build_services
from vigil.api.routes import router
from vigil.config import Settings, get_settings
from vigil.llm import LLMClient
from vigil.rag.store import VectorStore

STATIC_DIR = Path(__file__).resolve().parent / "static"
logger = logging.getLogger(__name__)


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
        if settings.env == "prod" and settings.api_key is None:
            logger.warning("VIGIL_ENV=prod but VIGIL_API_KEY is unset: write endpoints are public")
        if settings.env == "prod" and "*" in settings.cors_origins:
            logger.warning("VIGIL_ENV=prod but VIGIL_CORS_ORIGINS is '*': restrict it")
        app.state.services = services or build_services(settings, llm=llm, store=store)
        yield

    app = FastAPI(
        title="Vigil",
        description="Vision-grounded safety compliance copilot",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router)
    app.mount("/app", StaticFiles(directory=STATIC_DIR, html=True), name="app")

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
