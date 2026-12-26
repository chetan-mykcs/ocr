"""FastAPI application factory for Universal Offline Document Intelligence."""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

# Ensure both project root and backend/ are on sys.path for consistent imports.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_BACKEND_DIR = Path(__file__).resolve().parents[1]
for _p in (str(_PROJECT_ROOT), str(_BACKEND_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from backend.app.api.v1.router import router as v1_router
from backend.app.core.config import get_settings
from backend.app.database import get_db
from backend.app.services.llm import get_llm_engine
from backend.app.services.workers.job_queue import IngestionJobQueue
from backend.app.services.ocr import OCRManager


def create_app() -> FastAPI:
    """Create and configure the offline-first FastAPI application."""
    settings = get_settings()
    frontend_dir = _PROJECT_ROOT / "frontend"

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings.ensure_directories()
        db = get_db()
        db.ensure_initialized()

        ocr_manager = OCRManager()
        job_queue = IngestionJobQueue(db=db, settings=settings, ocr_manager=ocr_manager)
        job_queue.start()

        app.state.ocr_manager = ocr_manager
        app.state.job_queue = job_queue
        try:
            yield
        finally:
            get_llm_engine().shutdown()
            job_queue.stop(timeout=5.0)

    app = FastAPI(
        title="Offline Document Intelligence",
        description="Local-first, prompt-driven, evidence-backed document intelligence API.",
        version="0.1.0",
        lifespan=lifespan,
    )

    # Strict localhost-only CORS (zero external origins).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:8000",
            "http://127.0.0.1:8000",
            "http://localhost:4200",
            "http://127.0.0.1:4200",
        ],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Accept"],
    )

    app.include_router(v1_router, prefix="/api/v1")

    if frontend_dir.exists():
        app.mount("/static", StaticFiles(directory=str(frontend_dir)), name="static")

        @app.get("/", include_in_schema=False)
        def serve_index() -> FileResponse:
            return FileResponse(str(frontend_dir / "index.html"))

    return app


app = create_app()
