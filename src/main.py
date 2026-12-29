"""FastAPI 应用工厂与生命周期管理。"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

import httpx
from fastapi import FastAPI
from openai import AsyncOpenAI

from src.api.routes_check import router as check_router
from src.api.routes_health import router as health_router
from src.config import AppConfig, load_config
from src.db.engine import DatabaseManager
from src.db.repository import TaskRepository
from src.services.callback import CallbackDispatcher
from src.services.checker import TableCheckerService
from src.services.llm_client import LLMClient

logger = logging.getLogger(__name__)


def create_app(
    config: AppConfig | None = None,
    *,
    openai_client: AsyncOpenAI | None = None,
    callback_http_client: httpx.AsyncClient | None = None,
    auto_create_db: bool = True,
) -> FastAPI:
    """创建并配置 FastAPI 应用实例，支持测试时注入 Mock 客户端与内存库。"""
    resolved_config = config or load_config()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db_manager = DatabaseManager(resolved_config.database)
        if auto_create_db:
            await db_manager.ensure_database_exists()
        await db_manager.init_tables()

        repo = TaskRepository(
            db_manager.session_factory,
            serialize_writes=db_manager.db_cfg.is_sqlite,
        )
        interrupted = await repo.mark_interrupted_tasks()
        if interrupted:
            logger.warning("启动恢复：已将 %d 个遗留未完成任务标记为 interrupted", interrupted)

        llm_client = LLMClient(resolved_config.llm, openai_client=openai_client)
        callback_dispatcher = CallbackDispatcher(
            resolved_config.callback, http_client=callback_http_client
        )
        checker = TableCheckerService(
            config=resolved_config,
            repo=repo,
            llm_client=llm_client,
            callback_dispatcher=callback_dispatcher,
        )

        app.state.config = resolved_config
        app.state.db_manager = db_manager
        app.state.repo = repo
        app.state.llm_client = llm_client
        app.state.callback_dispatcher = callback_dispatcher
        app.state.checker = checker

        try:
            yield
        finally:
            await checker.shutdown()
            await llm_client.close()
            await callback_dispatcher.close()
            await db_manager.close()

    app = FastAPI(
        title="表格错别字校验服务",
        version="0.1.0",
        description="基于 FastAPI 与 OpenAI 兼容大模型的表格 JSON 行级错别字校验服务",
        lifespan=lifespan,
    )
    app.include_router(health_router)
    app.include_router(check_router)
    return app
