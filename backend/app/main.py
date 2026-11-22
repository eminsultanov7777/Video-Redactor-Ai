"""FastAPI application factory.

The interpreter guard runs before any third-party import. Startup prepares the
data root, creates or checks the database (never upgrades an existing one),
acquires the API single-instance lock, configures redacted logging and loads the
per-install session token. The built SPA, when present, is served at ``/``.
"""

from __future__ import annotations

from app.runtime.interpreter import require_supported_python

require_supported_python()

from collections.abc import AsyncIterator  # noqa: E402
from contextlib import asynccontextmanager  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402

from app.api import ai, jobs, projects, research, system, workflows  # noqa: E402
from app.ai.service import create_ai_runtime, default_adapters  # noqa: E402
from app.config import APP_NAME, APP_VERSION, Settings  # noqa: E402
from app.db.engine import Database  # noqa: E402
from app.db.schema import ensure_database  # noqa: E402
from app.jobs.catalog import default_registry  # noqa: E402
from app.jobs.queue import JobQueue  # noqa: E402
from app.runtime.instance import SingleInstance  # noqa: E402
from app.runtime.logging_setup import configure_logging  # noqa: E402
from app.security.body_limit import BodySizeLimitMiddleware  # noqa: E402
from app.security.local_auth import LocalAccessMiddleware, load_or_create_token  # noqa: E402
from app.storage.paths import REPOSITORY_ROOT, DataLayout  # noqa: E402

DEFAULT_FRONTEND_DIST = REPOSITORY_ROOT / "frontend" / "dist"


def create_app(settings: Settings | None = None, *, frontend_dist: Path | None = None) -> FastAPI:
    settings = settings or Settings()
    dist = (frontend_dist or DEFAULT_FRONTEND_DIST).resolve()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        layout = DataLayout(settings.data_root)
        layout.ensure()
        instance = SingleInstance(layout.folder("run") / "api")
        instance.acquire()
        database: Database | None = None
        try:
            configure_logging(layout.folder("logs"))
            ensure_database(layout.database_path)
            database = Database(layout.database_path)
            app.state.settings = settings
            app.state.layout = layout
            app.state.database = database
            app.state.queue = JobQueue(database, lease_seconds=settings.job_lease_seconds)
            app.state.registry = default_registry(settings)
            app.state.ai_runtime = create_ai_runtime(database, adapters=default_adapters(), data_root=layout.root)
            app.state.ai_gateway = app.state.ai_runtime.gateway
            app.state.token = load_or_create_token(layout.folder("run"))
            yield
        finally:
            if database is not None:
                database.dispose()
            instance.release()

    app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.include_router(system.router)
    app.include_router(jobs.router)
    app.include_router(ai.router)
    app.include_router(projects.router)
    app.include_router(research.router)
    app.include_router(workflows.router)
    ai.install_validation_handler(app)
    research.install_validation_handler(app)
    workflows.install_validation_handler(app)

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        """Serve the built SPA: real files from ``dist``, ``index.html`` for client routes."""
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404)
        index = dist / "index.html"
        if not index.is_file():
            raise HTTPException(status_code=404, detail="frontend is not built; run 'npm run build' in frontend/")
        candidate = (dist / path).resolve()
        if path and candidate.is_file() and dist in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    # Order: LocalAccessMiddleware runs first (outermost) and refuses unauthenticated requests without reading the
    # body; the body limit then counts the bytes actually received before anything parses them.
    app.add_middleware(BodySizeLimitMiddleware, max_body_bytes=settings.max_request_body_bytes)
    app.add_middleware(
        LocalAccessMiddleware, port=settings.api_port, token=lambda: app.state.token,
        extra_origins=settings.dev_origins,
    )
    return app


def build_openapi() -> dict[str, Any]:
    return create_app(Settings(data_root=Path.home() / ".openapi-unused")).openapi()
