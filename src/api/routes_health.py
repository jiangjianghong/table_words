"""健康检查路由。"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check(request: Request) -> JSONResponse:
    config = request.app.state.config
    repo = request.app.state.repo
    db_ok = False
    db_error: str | None = None
    try:
        db_ok = await repo.ping()
    except Exception as exc:  # noqa: BLE001
        db_error = f"{type(exc).__name__}: {exc}"

    payload = {
        "status": "ok" if db_ok else "degraded",
        "database": "connected" if db_ok else "disconnected",
        "database_error": db_error,
        "model": config.llm.model,
        "reasoning_effort": config.llm.reasoning_effort,
        "batch_size": config.llm.batch_size,
    }
    return JSONResponse(status_code=200 if db_ok else 503, content=payload)
