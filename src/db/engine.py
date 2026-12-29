"""异步数据库引擎管理与自动建库建表。"""

from __future__ import annotations

import re

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from src.config import DatabaseConfig
from src.db.models import Base

_DB_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_$-]{1,64}$")


class DatabaseManager:
    def __init__(self, db_cfg: DatabaseConfig) -> None:
        self.db_cfg = db_cfg
        self.engine: AsyncEngine = self._create_engine(db_cfg)
        if db_cfg.is_sqlite:
            self._enable_sqlite_foreign_keys(self.engine)
        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            bind=self.engine,
            expire_on_commit=False,
        )

    @staticmethod
    def _create_engine(db_cfg: DatabaseConfig) -> AsyncEngine:
        if db_cfg.is_sqlite:
            kwargs: dict = {"future": True}
            if ":memory:" in db_cfg.async_url:
                kwargs["poolclass"] = StaticPool
                kwargs["connect_args"] = {"check_same_thread": False}
            return create_async_engine(db_cfg.async_url, **kwargs)

        return create_async_engine(
            db_cfg.async_url,
            pool_size=db_cfg.pool_size,
            max_overflow=db_cfg.max_overflow,
            pool_pre_ping=True,
            pool_recycle=1800,
            future=True,
        )

    @staticmethod
    def _enable_sqlite_foreign_keys(engine: AsyncEngine) -> None:
        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    async def ensure_database_exists(self) -> None:
        """MySQL 模式下自动创建目标数据库（如不存在）。"""
        if self.db_cfg.is_sqlite or self.db_cfg.url:
            return
        db_name = self.db_cfg.database
        if not _DB_NAME_PATTERN.match(db_name):
            raise ValueError(f"非法数据库名称: {db_name}")

        import aiomysql

        conn = await aiomysql.connect(
            host=self.db_cfg.host,
            port=self.db_cfg.port,
            user=self.db_cfg.user,
            password=self.db_cfg.password,
            autocommit=True,
        )
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"CREATE DATABASE IF NOT EXISTS `{db_name}` "
                    "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
        finally:
            conn.close()

    async def init_tables(self) -> None:
        """启动时自动创建缺失的数据表。"""
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def close(self) -> None:
        await self.engine.dispose()
