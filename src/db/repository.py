"""任务与行级结果的异步仓储层。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.db.models import CheckTask, CheckTaskRow, utc_now


class TaskRepository:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        serialize_writes: bool = False,
    ) -> None:
        self.session_factory = session_factory
        self._conn_lock: asyncio.Lock | None = (
            asyncio.Lock() if serialize_writes else None
        )

    @asynccontextmanager
    async def _open_session(self) -> AsyncIterator[AsyncSession]:
        if self._conn_lock is not None:
            async with self._conn_lock:
                async with self.session_factory() as session:
                    yield session
        else:
            async with self.session_factory() as session:
                yield session

    async def ping(self) -> bool:
        async with self._open_session() as session:
            result = await session.execute(select(1))
            return result.scalar() == 1

    async def create_task(
        self,
        task_id: str,
        mode: str,
        rows: list[dict[str, Any]],
        options: dict[str, Any] | None = None,
        callback_url: str | None = None,
        callback_headers: dict[str, str] | None = None,
        callback_meta: dict[str, Any] | None = None,
    ) -> CheckTask:
        now = utc_now()
        callback_status = "pending" if (mode == "async" and callback_url) else "none"
        task = CheckTask(
            id=task_id,
            mode=mode,
            status="pending",
            total_rows=len(rows),
            completed_rows=0,
            valid_rows=0,
            invalid_rows=0,
            failed_rows=0,
            options_json=options,
            callback_url=callback_url,
            callback_headers_json=callback_headers,
            callback_meta_json=callback_meta,
            callback_status=callback_status,
            callback_attempts=0,
            created_at=now,
            updated_at=now,
        )
        task_rows = [
            CheckTaskRow(
                task_id=task_id,
                row_index=idx,
                row_data_json=row,
                status="pending",
                is_valid=None,
                errors_json=[],
                retry_count=0,
                created_at=now,
                updated_at=now,
            )
            for idx, row in enumerate(rows)
        ]
        async with self._open_session() as session:
            session.add(task)
            session.add_all(task_rows)
            await session.commit()
            await session.refresh(task)
            return task

    async def mark_task_running(self, task_id: str) -> None:
        now = utc_now()
        async with self._open_session() as session:
            await session.execute(
                update(CheckTask)
                .where(CheckTask.id == task_id)
                .values(status="running", started_at=now, updated_at=now)
            )
            await session.commit()

    async def update_row_result(
        self,
        task_id: str,
        row_index: int,
        *,
        status: str,
        is_valid: bool | None,
        errors: list[dict[str, Any]],
        error_message: str | None = None,
        retry_count: int = 0,
        latency_ms: int | None = None,
        raw_llm_output: str | None = None,
    ) -> None:
        now = utc_now()
        valid_inc = 1 if (status == "success" and is_valid is True) else 0
        invalid_inc = 1 if (status == "success" and is_valid is False) else 0
        failed_inc = 1 if status == "failed" else 0

        async with self._open_session() as session:
            await session.execute(
                update(CheckTaskRow)
                .where(
                    CheckTaskRow.task_id == task_id,
                    CheckTaskRow.row_index == row_index,
                )
                .values(
                    status=status,
                    is_valid=is_valid,
                    errors_json=errors,
                    error_message=error_message,
                    retry_count=retry_count,
                    latency_ms=latency_ms,
                    raw_llm_output=raw_llm_output,
                    updated_at=now,
                )
            )
            await session.execute(
                update(CheckTask)
                .where(CheckTask.id == task_id)
                .values(
                    completed_rows=CheckTask.completed_rows + 1,
                    valid_rows=CheckTask.valid_rows + valid_inc,
                    invalid_rows=CheckTask.invalid_rows + invalid_inc,
                    failed_rows=CheckTask.failed_rows + failed_inc,
                    updated_at=now,
                )
            )
            await session.commit()

    async def finalize_task(self, task_id: str) -> CheckTask | None:
        now = utc_now()
        async with self._open_session() as session:
            task = await session.get(CheckTask, task_id)
            if task is None:
                return None

            stats_stmt = select(
                func.sum(
                    case((CheckTaskRow.status.in_(["success", "failed"]), 1), else_=0)
                ).label("completed_rows"),
                func.sum(
                    case(
                        (
                            (CheckTaskRow.status == "success")
                            & (CheckTaskRow.is_valid.is_(True)),
                            1,
                        ),
                        else_=0,
                    )
                ).label("valid_rows"),
                func.sum(
                    case(
                        (
                            (CheckTaskRow.status == "success")
                            & (CheckTaskRow.is_valid.is_(False)),
                            1,
                        ),
                        else_=0,
                    )
                ).label("invalid_rows"),
                func.sum(case((CheckTaskRow.status == "failed", 1), else_=0)).label(
                    "failed_rows"
                ),
            ).where(CheckTaskRow.task_id == task_id)
            row = (await session.execute(stats_stmt)).one()

            task.completed_rows = int(row.completed_rows or 0)
            task.valid_rows = int(row.valid_rows or 0)
            task.invalid_rows = int(row.invalid_rows or 0)
            task.failed_rows = int(row.failed_rows or 0)

            if task.total_rows > 0 and task.failed_rows >= task.total_rows:
                final_status = "failed"
            elif task.failed_rows > 0:
                final_status = "partial_failed"
            else:
                final_status = "completed"

            task.status = final_status
            task.finished_at = now
            task.updated_at = now
            await session.commit()
            await session.refresh(task)
            return task

    async def update_callback_status(
        self,
        task_id: str,
        *,
        status: str,
        attempts: int,
        last_error: str | None = None,
    ) -> CheckTask | None:
        now = utc_now()
        async with self._open_session() as session:
            await session.execute(
                update(CheckTask)
                .where(CheckTask.id == task_id)
                .values(
                    callback_status=status,
                    callback_attempts=attempts,
                    callback_last_error=last_error,
                    updated_at=now,
                )
            )
            await session.commit()
            return await session.get(CheckTask, task_id)

    async def mark_interrupted_tasks(self) -> int:
        now = utc_now()
        async with self._open_session() as session:
            result = await session.execute(
                update(CheckTask)
                .where(CheckTask.status.in_(["pending", "running"]))
                .values(status="interrupted", finished_at=now, updated_at=now)
            )
            await session.commit()
            return int(result.rowcount or 0)

    async def get_task(self, task_id: str) -> CheckTask | None:
        async with self._open_session() as session:
            return await session.get(CheckTask, task_id)

    async def get_all_task_rows(self, task_id: str) -> list[CheckTaskRow]:
        async with self._open_session() as session:
            stmt = (
                select(CheckTaskRow)
                .where(CheckTaskRow.task_id == task_id)
                .order_by(CheckTaskRow.row_index.asc())
            )
            result = await session.execute(stmt)
            return list(result.scalars().all())

    async def get_task_rows(
        self,
        task_id: str,
        *,
        only_invalid: bool = False,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[int, list[CheckTaskRow]]:
        conditions = [CheckTaskRow.task_id == task_id]
        if only_invalid:
            conditions.append(
                (CheckTaskRow.is_valid.is_(False)) | (CheckTaskRow.status == "failed")
            )
        if status:
            conditions.append(CheckTaskRow.status == status)

        async with self._open_session() as session:
            count_stmt = select(func.count()).select_from(CheckTaskRow).where(*conditions)
            total = int((await session.execute(count_stmt)).scalar() or 0)

            offset = (page - 1) * page_size
            items_stmt = (
                select(CheckTaskRow)
                .where(*conditions)
                .order_by(CheckTaskRow.row_index.asc())
                .offset(offset)
                .limit(page_size)
            )
            items = list((await session.execute(items_stmt)).scalars().all())
            return total, items

    async def list_tasks(
        self,
        *,
        status: str | None = None,
        mode: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[int, list[CheckTask]]:
        conditions = []
        if status:
            conditions.append(CheckTask.status == status)
        if mode:
            conditions.append(CheckTask.mode == mode)

        async with self._open_session() as session:
            count_stmt = select(func.count()).select_from(CheckTask)
            if conditions:
                count_stmt = count_stmt.where(*conditions)
            total = int((await session.execute(count_stmt)).scalar() or 0)

            offset = (page - 1) * page_size
            items_stmt = (
                select(CheckTask)
                .order_by(CheckTask.created_at.desc())
                .offset(offset)
                .limit(page_size)
            )
            if conditions:
                items_stmt = items_stmt.where(*conditions)
            items = list((await session.execute(items_stmt)).scalars().all())
            return total, items
