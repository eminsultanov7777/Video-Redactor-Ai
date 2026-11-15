"""FastAPI entry point. This milestone intentionally starts no job workers."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable

from src.runtime.interpreter import require_supported_python

require_supported_python()

from fastapi import FastAPI

from src.runtime.lifecycle import ApplicationRuntime


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SKILLS_ROOT = REPOSITORY_ROOT / "skills"


def create_app(runtime_factory: Callable[[], ApplicationRuntime] | None = None) -> FastAPI:
    factory = runtime_factory or (lambda: ApplicationRuntime(REPOSITORY_ROOT, SKILLS_ROOT))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        runtime = factory()
        runtime.start()
        app.state.runtime = runtime
        try:
            yield
        finally:
            await runtime.stop()

    application = FastAPI(title="GTA VI Content Factory", version="0.1.0", lifespan=lifespan)

    @application.get("/health", tags=["runtime"])
    async def health() -> dict[str, str]:
        return {"status": "ok", "mode": "scaffold-only"}

    return application


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("src.main:app", host="127.0.0.1", port=8000, workers=1, reload=False)
