"""表格错别字校验接口的请求/响应/进度/回调 Schema 定义。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

CheckMode = Literal["sync", "async"]
StrictnessLevel = Literal["loose", "normal", "strict"]
TaskStatus = Literal[
    "pending",
    "running",
    "completed",
    "partial_failed",
    "failed",
    "interrupted",
]
RowStatus = Literal["pending", "running", "success", "failed"]
CallbackStatus = Literal["none", "pending", "success", "failed"]


class CheckOptions(BaseModel):
    strictness: StrictnessLevel | None = None
    ignore_fields: list[str] = Field(default_factory=list)
    whitelist_terms: list[str] = Field(default_factory=list)
    custom_rules: list[str] = Field(default_factory=list)


class CheckRequest(BaseModel):
    rows: list[dict[str, Any]] = Field(..., min_length=1, description="表格行列表")
    mode: CheckMode = Field(default="sync", description="执行模式: sync | async")
    callback_url: str | None = Field(
        default=None, description="异步任务完成后的 HTTP/HTTPS 回调地址"
    )
    callback_headers: dict[str, str] | None = Field(
        default=None, description="异步回调附带的自定义请求头"
    )
    callback_meta: dict[str, Any] | None = Field(
        default=None, description="异步回调原样透传的业务上下文数据"
    )
    options: CheckOptions | None = Field(
        default=None, description="本次校验的自定义偏好配置"
    )

    @field_validator("callback_url")
    @classmethod
    def _validate_callback_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not (cleaned.startswith("http://") or cleaned.startswith("https://")):
            raise ValueError("callback_url 必须以 http:// 或 https:// 开头")
        return cleaned


class FieldError(BaseModel):
    field: str = Field(..., description="出错字段名（表头）")
    original: str = Field(..., description="原文错误片段")
    suggestion: str = Field(..., description="建议修改为")
    reason: str = Field(..., description="错误原因说明")


class RowResult(BaseModel):
    row_index: int
    status: RowStatus
    is_valid: bool | None = None
    errors: list[FieldError] = Field(default_factory=list)
    error_message: str | None = None
    latency_ms: int | None = None
    row_data: dict[str, Any] | None = None


class TaskSummary(BaseModel):
    total_rows: int
    completed_rows: int
    valid_rows: int
    invalid_rows: int
    failed_rows: int
    progress: float = Field(..., ge=0.0, le=100.0)

    @classmethod
    def from_counts(
        cls,
        total_rows: int,
        completed_rows: int,
        valid_rows: int,
        invalid_rows: int,
        failed_rows: int,
    ) -> "TaskSummary":
        if total_rows <= 0:
            progress = 100.0
        else:
            progress = round(min(completed_rows / total_rows * 100.0, 100.0), 2)
        return cls(
            total_rows=total_rows,
            completed_rows=completed_rows,
            valid_rows=valid_rows,
            invalid_rows=invalid_rows,
            failed_rows=failed_rows,
            progress=progress,
        )


class CallbackInfo(BaseModel):
    url: str | None = None
    status: CallbackStatus = "none"
    attempts: int = 0
    last_error: str | None = None


class SyncCheckResponse(BaseModel):
    task_id: str
    mode: CheckMode = "sync"
    status: TaskStatus
    summary: TaskSummary
    results: list[RowResult]
    created_at: datetime | None = None
    finished_at: datetime | None = None


class AsyncCheckResponse(BaseModel):
    task_id: str
    mode: CheckMode = "async"
    status: TaskStatus = "pending"
    total_rows: int
    status_url: str
    results_url: str
    created_at: datetime | None = None


class TaskStatusResponse(BaseModel):
    task_id: str
    mode: CheckMode
    status: TaskStatus
    summary: TaskSummary
    callback: CallbackInfo
    results: list[RowResult] | None = None
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    updated_at: datetime | None = None


class TaskResultsPageResponse(BaseModel):
    task_id: str
    status: TaskStatus
    page: int
    page_size: int
    total: int
    items: list[RowResult]


class TaskListItem(BaseModel):
    task_id: str
    mode: CheckMode
    status: TaskStatus
    summary: TaskSummary
    callback_status: CallbackStatus
    created_at: datetime | None = None
    finished_at: datetime | None = None


class TaskListResponse(BaseModel):
    page: int
    page_size: int
    total: int
    items: list[TaskListItem]


class CallbackPayload(BaseModel):
    task_id: str
    mode: CheckMode
    status: TaskStatus
    summary: TaskSummary
    results: list[RowResult]
    callback_meta: dict[str, Any] | None = None
    created_at: datetime | None = None
    finished_at: datetime | None = None
