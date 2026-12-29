"""表格错别字校验与任务查询路由。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from src.schemas.check import (
    AsyncCheckResponse,
    CallbackInfo,
    CheckMode,
    CheckRequest,
    RowStatus,
    SyncCheckResponse,
    TaskListResponse,
    TaskResultsPageResponse,
    TaskStatus,
    TaskStatusResponse,
)
from src.services.checker import (
    RequestValidationError,
    TableCheckerService,
    TaskNotFoundError,
    TaskStateError,
)

router = APIRouter(prefix="/api/v1", tags=["check"])


def _get_checker(request: Request) -> TableCheckerService:
    return request.app.state.checker


@router.post(
    "/check",
    response_model=SyncCheckResponse | AsyncCheckResponse,
    summary="提交表格错别字校验（支持 sync / async）",
)
async def submit_check(req: CheckRequest, request: Request) -> JSONResponse:
    checker = _get_checker(request)
    try:
        result = await checker.submit_check(req)
    except RequestValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    status_code = 202 if isinstance(result, AsyncCheckResponse) else 200
    return JSONResponse(status_code=status_code, content=result.model_dump(mode="json"))


@router.get(
    "/tasks/{task_id}",
    response_model=TaskStatusResponse,
    summary="查询任务状态、实时进度及可选结果明细",
)
async def get_task_status(
    task_id: str,
    request: Request,
    include_results: bool = Query(default=False, description="是否一并返回全部行结果"),
) -> TaskStatusResponse:
    checker = _get_checker(request)
    try:
        return await checker.get_task_status(task_id, include_results=include_results)
    except TaskNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get(
    "/tasks/{task_id}/results",
    response_model=TaskResultsPageResponse,
    summary="分页/筛选查询任务行级校验结果",
)
async def get_task_results(
    task_id: str,
    request: Request,
    only_invalid: bool = Query(
        default=False, description="是否仅返回有错别字或失败的行"
    ),
    status: RowStatus | None = Query(default=None, description="按行状态筛选"),
    include_raw: bool = Query(default=False, description="是否附带原始 row_data"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=500),
) -> TaskResultsPageResponse:
    checker = _get_checker(request)
    try:
        return await checker.get_task_results_page(
            task_id,
            only_invalid=only_invalid,
            status=status,
            include_raw=include_raw,
            page=page,
            page_size=page_size,
        )
    except TaskNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get(
    "/tasks",
    response_model=TaskListResponse,
    summary="分页查询历史校验任务列表",
)
async def list_tasks(
    request: Request,
    status: TaskStatus | None = Query(default=None, description="按任务状态筛选"),
    mode: CheckMode | None = Query(default=None, description="按执行模式筛选"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
) -> TaskListResponse:
    checker = _get_checker(request)
    return await checker.list_tasks(
        status=status,
        mode=mode,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/tasks/{task_id}/callback/retry",
    response_model=CallbackInfo,
    summary="手动重新推送异步任务回调",
)
async def retry_task_callback(task_id: str, request: Request) -> CallbackInfo:
    checker = _get_checker(request)
    try:
        return await checker.retry_callback(task_id)
    except TaskNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RequestValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except TaskStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
