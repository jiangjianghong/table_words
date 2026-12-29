"""表格错别字校验任务编排服务（支持 sync/async 与并发执行）。"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from src.config import AppConfig
from src.db.models import CheckTask, CheckTaskRow
from src.db.repository import TaskRepository
from src.schemas.check import (
    AsyncCheckResponse,
    CallbackInfo,
    CallbackPayload,
    CheckRequest,
    FieldError,
    RowResult,
    SyncCheckResponse,
    TaskListItem,
    TaskListResponse,
    TaskResultsPageResponse,
    TaskStatusResponse,
    TaskSummary,
)
from src.services.callback import CallbackDispatcher
from src.services.llm_client import LLMClient
from src.services.prompt_builder import (
    EffectiveCheckOptions,
    filter_row_for_check,
    merge_options,
)

logger = logging.getLogger(__name__)


class RequestValidationError(ValueError):
    """业务层参数校验异常（映射为 HTTP 400）。"""


class TaskNotFoundError(LookupError):
    """任务不存在异常（映射为 HTTP 404）。"""


class TaskStateError(RuntimeError):
    """任务当前状态不支持该操作（映射为 HTTP 409）。"""


def _build_summary(task: CheckTask) -> TaskSummary:
    return TaskSummary.from_counts(
        total_rows=task.total_rows,
        completed_rows=task.completed_rows,
        valid_rows=task.valid_rows,
        invalid_rows=task.invalid_rows,
        failed_rows=task.failed_rows,
    )


def _build_row_result(row: CheckTaskRow, *, include_raw: bool = False) -> RowResult:
    raw_errors = row.errors_json or []
    errors = [FieldError.model_validate(item) for item in raw_errors]
    return RowResult(
        row_index=row.row_index,
        status=row.status,  # type: ignore[arg-type]
        is_valid=row.is_valid,
        errors=errors,
        error_message=row.error_message,
        latency_ms=row.latency_ms,
        row_data=row.row_data_json if include_raw else None,
    )


def _build_callback_info(task: CheckTask) -> CallbackInfo:
    return CallbackInfo(
        url=task.callback_url,
        status=task.callback_status,  # type: ignore[arg-type]
        attempts=task.callback_attempts,
        last_error=task.callback_last_error,
    )


class TableCheckerService:
    def __init__(
        self,
        config: AppConfig,
        repo: TaskRepository,
        llm_client: LLMClient,
        callback_dispatcher: CallbackDispatcher,
    ) -> None:
        self.config = config
        self.repo = repo
        self.llm_client = llm_client
        self.callback_dispatcher = callback_dispatcher
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    async def submit_check(
        self, req: CheckRequest
    ) -> SyncCheckResponse | AsyncCheckResponse:
        max_rows = self.config.check.max_rows_per_request
        if len(req.rows) > max_rows:
            raise RequestValidationError(
                f"单次请求行数 ({len(req.rows)}) 超过上限 ({max_rows})"
            )

        effective_options = merge_options(self.config.check, req.options)
        task_id = str(uuid.uuid4())
        task = await self.repo.create_task(
            task_id=task_id,
            mode=req.mode,
            rows=req.rows,
            options=effective_options.to_dict(),
            callback_url=req.callback_url if req.mode == "async" else None,
            callback_headers=req.callback_headers if req.mode == "async" else None,
            callback_meta=req.callback_meta if req.mode == "async" else None,
        )

        if req.mode == "sync":
            await self._execute_task(
                task_id=task_id,
                rows=req.rows,
                options=effective_options,
                is_async=False,
                callback_url=None,
                callback_headers=None,
                callback_meta=None,
            )
            final_task = await self.repo.get_task(task_id)
            assert final_task is not None
            row_records = await self.repo.get_all_task_rows(task_id)
            return SyncCheckResponse(
                task_id=final_task.id,
                mode="sync",
                status=final_task.status,  # type: ignore[arg-type]
                summary=_build_summary(final_task),
                results=[_build_row_result(item) for item in row_records],
                created_at=final_task.created_at,
                finished_at=final_task.finished_at,
            )

        bg_task = asyncio.create_task(
            self._execute_task(
                task_id=task_id,
                rows=req.rows,
                options=effective_options,
                is_async=True,
                callback_url=req.callback_url,
                callback_headers=req.callback_headers,
                callback_meta=req.callback_meta,
            ),
            name=f"check-task-{task_id}",
        )
        self._bg_tasks.add(bg_task)
        bg_task.add_done_callback(self._bg_tasks.discard)

        return AsyncCheckResponse(
            task_id=task.id,
            mode="async",
            status="pending",
            total_rows=task.total_rows,
            status_url=f"/api/v1/tasks/{task.id}",
            results_url=f"/api/v1/tasks/{task.id}/results",
            created_at=task.created_at,
        )

    async def _execute_task(
        self,
        *,
        task_id: str,
        rows: list[dict[str, Any]],
        options: EffectiveCheckOptions,
        is_async: bool,
        callback_url: str | None,
        callback_headers: dict[str, str] | None,
        callback_meta: dict[str, Any] | None,
    ) -> None:
        try:
            await self.repo.mark_task_running(task_id)
            await asyncio.gather(
                *[
                    self._process_row(task_id, idx, row, options)
                    for idx, row in enumerate(rows)
                ]
            )
            final_task = await self.repo.finalize_task(task_id)
            if is_async and callback_url and final_task is not None:
                row_records = await self.repo.get_all_task_rows(task_id)
                payload = CallbackPayload(
                    task_id=final_task.id,
                    mode=final_task.mode,  # type: ignore[arg-type]
                    status=final_task.status,  # type: ignore[arg-type]
                    summary=_build_summary(final_task),
                    results=[_build_row_result(item) for item in row_records],
                    callback_meta=callback_meta,
                    created_at=final_task.created_at,
                    finished_at=final_task.finished_at,
                )
                await self.callback_dispatcher.dispatch(
                    task_id=task_id,
                    callback_url=callback_url,
                    payload=payload,
                    callback_headers=callback_headers,
                    repo=self.repo,
                )
        except asyncio.CancelledError:
            logger.info("任务 %s 因服务关闭被取消", task_id)
            raise
        except Exception:  # noqa: BLE001
            logger.exception("任务 %s 执行出现未预期异常", task_id)

    async def _process_row(
        self,
        task_id: str,
        row_index: int,
        row: dict[str, Any],
        options: EffectiveCheckOptions,
    ) -> None:
        filtered = filter_row_for_check(
            row=row,
            ignore_fields=options.ignore_fields,
            skip_empty=options.skip_empty_rows,
        )
        if not filtered:
            await self.repo.update_row_result(
                task_id,
                row_index,
                status="success",
                is_valid=True,
                errors=[],
                error_message=None,
                retry_count=0,
                latency_ms=0,
                raw_llm_output=None,
            )
            return

        try:
            result = await self.llm_client.check_row(filtered, options)
            await self.repo.update_row_result(
                task_id,
                row_index,
                status="success",
                is_valid=result.is_valid,
                errors=[err.model_dump() for err in result.errors],
                error_message=None,
                retry_count=result.retry_count,
                latency_ms=result.latency_ms,
                raw_llm_output=result.raw_output,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "任务 %s 第 %d 行校验最终失败: %s",
                task_id,
                row_index,
                exc,
            )
            await self.repo.update_row_result(
                task_id,
                row_index,
                status="failed",
                is_valid=None,
                errors=[],
                error_message=f"{type(exc).__name__}: {exc}",
                retry_count=self.config.llm.max_retries,
                latency_ms=None,
                raw_llm_output=None,
            )

    async def get_task_status(
        self, task_id: str, *, include_results: bool = False
    ) -> TaskStatusResponse:
        task = await self.repo.get_task(task_id)
        if task is None:
            raise TaskNotFoundError(f"任务不存在: {task_id}")

        results: list[RowResult] | None = None
        if include_results:
            rows = await self.repo.get_all_task_rows(task_id)
            results = [_build_row_result(item) for item in rows]

        return TaskStatusResponse(
            task_id=task.id,
            mode=task.mode,  # type: ignore[arg-type]
            status=task.status,  # type: ignore[arg-type]
            summary=_build_summary(task),
            callback=_build_callback_info(task),
            results=results,
            created_at=task.created_at,
            started_at=task.started_at,
            finished_at=task.finished_at,
            updated_at=task.updated_at,
        )

    async def get_task_results_page(
        self,
        task_id: str,
        *,
        only_invalid: bool = False,
        status: str | None = None,
        include_raw: bool = False,
        page: int = 1,
        page_size: int = 50,
    ) -> TaskResultsPageResponse:
        task = await self.repo.get_task(task_id)
        if task is None:
            raise TaskNotFoundError(f"任务不存在: {task_id}")

        total, rows = await self.repo.get_task_rows(
            task_id,
            only_invalid=only_invalid,
            status=status,
            page=page,
            page_size=page_size,
        )
        return TaskResultsPageResponse(
            task_id=task.id,
            status=task.status,  # type: ignore[arg-type]
            page=page,
            page_size=page_size,
            total=total,
            items=[_build_row_result(item, include_raw=include_raw) for item in rows],
        )

    async def list_tasks(
        self,
        *,
        status: str | None = None,
        mode: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> TaskListResponse:
        total, tasks = await self.repo.list_tasks(
            status=status,
            mode=mode,
            page=page,
            page_size=page_size,
        )
        return TaskListResponse(
            page=page,
            page_size=page_size,
            total=total,
            items=[
                TaskListItem(
                    task_id=t.id,
                    mode=t.mode,  # type: ignore[arg-type]
                    status=t.status,  # type: ignore[arg-type]
                    summary=_build_summary(t),
                    callback_status=t.callback_status,  # type: ignore[arg-type]
                    created_at=t.created_at,
                    finished_at=t.finished_at,
                )
                for t in tasks
            ],
        )

    async def retry_callback(self, task_id: str) -> CallbackInfo:
        task = await self.repo.get_task(task_id)
        if task is None:
            raise TaskNotFoundError(f"任务不存在: {task_id}")
        if not task.callback_url:
            raise RequestValidationError("该任务未配置 callback_url，无法重新推送")
        if task.status in {"pending", "running"}:
            raise TaskStateError("任务尚未完成，暂不支持重新推送回调")

        rows = await self.repo.get_all_task_rows(task_id)
        payload = CallbackPayload(
            task_id=task.id,
            mode=task.mode,  # type: ignore[arg-type]
            status=task.status,  # type: ignore[arg-type]
            summary=_build_summary(task),
            results=[_build_row_result(item) for item in rows],
            callback_meta=task.callback_meta_json,
            created_at=task.created_at,
            finished_at=task.finished_at,
        )
        return await self.callback_dispatcher.dispatch(
            task_id=task.id,
            callback_url=task.callback_url,
            payload=payload,
            callback_headers=task.callback_headers_json,
            repo=self.repo,
        )

    async def shutdown(self) -> None:
        if not self._bg_tasks:
            return
        pending = list(self._bg_tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        self._bg_tasks.clear()
