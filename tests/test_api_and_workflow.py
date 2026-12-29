"""FastAPI 接口与端到端工作流集成测试（基于 SQLite 内存库与 Mock 客户端）。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, Callable

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from src.config import AppConfig, CallbackConfig, CheckConfig, DatabaseConfig, LLMConfig
from src.db.engine import DatabaseManager
from src.db.models import CheckTask
from src.db.repository import TaskRepository
from src.main import create_app


class FakeChatCompletions:
    def __init__(
        self,
        handler: Callable[[dict[str, Any]], str | Exception],
        delay: float = 0.0,
    ) -> None:
        self._handler = handler
        self._delay = delay
        self.calls: list[dict[str, Any]] = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self._delay > 0:
                await asyncio.sleep(self._delay)
            outcome = self._handler(kwargs)
            if isinstance(outcome, Exception):
                raise outcome
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=outcome))]
            )
        finally:
            self.in_flight -= 1


class FakeOpenAIClient:
    def __init__(
        self,
        handler: Callable[[dict[str, Any]], str | Exception],
        delay: float = 0.0,
    ) -> None:
        self.chat = SimpleNamespace(
            completions=FakeChatCompletions(handler=handler, delay=delay)
        )

    async def close(self) -> None:
        pass


def _make_config(
    *,
    batch_size: int = 3,
    max_retries: int = 1,
    reasoning_effort: str = "none",
    max_rows_per_request: int = 1000,
    callback_max_retries: int = 2,
) -> AppConfig:
    return AppConfig(
        llm=LLMConfig(
            base_url="http://mock-llm/v1",
            api_key="sk-mock",
            model="qwen3.5-122b-a10b",
            reasoning_effort=reasoning_effort,  # type: ignore[arg-type]
            batch_size=batch_size,
            max_retries=max_retries,
            retry_base_delay=0.0,
        ),
        database=DatabaseConfig(url="sqlite+aiosqlite:///:memory:"),
        check=CheckConfig(max_rows_per_request=max_rows_per_request),
        callback=CallbackConfig(
            timeout=5.0,
            max_retries=callback_max_retries,
            retry_delays=[0.0, 0.0],
        ),
    )


def _extract_row_from_kwargs(kwargs: dict[str, Any]) -> dict[str, str]:
    user_text = kwargs["messages"][-1]["content"]
    _, json_part = user_text.split("\n", 1)
    return json.loads(json_part)


@pytest.mark.asyncio
async def test_health_and_sync_check_with_custom_options() -> None:
    def handler(kwargs: dict[str, Any]) -> str:
        assert kwargs["reasoning_effort"] == "none"
        row = _extract_row_from_kwargs(kwargs)
        assert "编号" not in row
        if "建社" in row.get("项目名称", ""):
            return json.dumps(
                {
                    "is_valid": False,
                    "errors": [
                        {
                            "field": "项目名称",
                            "original": "建社",
                            "suggestion": "建设",
                            "reason": "同音错别字",
                        },
                        {
                            "field": "备注",
                            "original": "完诚",
                            "suggestion": "完成",
                            "reason": "同音错别字",
                        },
                    ],
                },
                ensure_ascii=False,
            )
        return '{"is_valid": true, "errors": []}'

    fake_llm = FakeOpenAIClient(handler)
    app = create_app(_make_config(), openai_client=fake_llm, auto_create_db=False)  # type: ignore[arg-type]

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"
            assert health.json()["reasoning_effort"] == "none"

            resp = await client.post(
                "/api/v1/check",
                json={
                    "rows": [
                        {
                            "编号": "XM-001",
                            "项目名称": "智慧城市建社方案",
                            "备注": "按期完诚",
                        },
                        {
                            "编号": "XM-002",
                            "项目名称": "数据治理平台",
                            "备注": "正常推进",
                        },
                        {
                            "编号": "XM-003",
                        },
                    ],
                    "options": {
                        "strictness": "strict",
                        "ignore_fields": ["编号"],
                        "whitelist_terms": ["数仓"],
                        "custom_rules": ["重点检查形近字"],
                    },
                },
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["mode"] == "sync"
            assert data["status"] == "completed"
            assert data["summary"]["total_rows"] == 3
            assert data["summary"]["valid_rows"] == 2
            assert data["summary"]["invalid_rows"] == 1
            assert data["summary"]["failed_rows"] == 0
            assert data["summary"]["progress"] == 100.0
            assert data["results"][0]["is_valid"] is False
            assert len(data["results"][0]["errors"]) == 2
            assert data["results"][2]["is_valid"] is True
            # 第 3 行过滤后无待检文本，不消耗 LLM 调用
            assert len(fake_llm.chat.completions.calls) == 2
            # 确认偏好已写入 System Prompt
            system_prompt = fake_llm.chat.completions.calls[0]["messages"][0]["content"]
            assert "数仓" in system_prompt
            assert "重点检查形近字" in system_prompt
            assert "strict" in system_prompt


@pytest.mark.asyncio
async def test_partial_failure_isolation_and_concurrency_limit() -> None:
    attempts: dict[str, int] = {}

    def handler(kwargs: dict[str, Any]) -> str | Exception:
        row = _extract_row_from_kwargs(kwargs)
        name = row["名称"]
        attempts[name] = attempts.get(name, 0) + 1
        if name == "必挂行":
            return RuntimeError("llm upstream error")
        return '{"is_valid": true, "errors": []}'

    fake_llm = FakeOpenAIClient(handler, delay=0.05)
    app = create_app(
        _make_config(batch_size=3, max_retries=1),
        openai_client=fake_llm,  # type: ignore[arg-type]
        auto_create_db=False,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            rows = [{"名称": f"正常行-{i}"} for i in range(6)]
            rows.append({"名称": "必挂行"})
            resp = await client.post("/api/v1/check", json={"rows": rows, "mode": "sync"})
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "partial_failed"
            assert data["summary"]["valid_rows"] == 6
            assert data["summary"]["failed_rows"] == 1
            assert data["results"][-1]["status"] == "failed"
            assert data["results"][-1]["is_valid"] is None
            assert "RuntimeError" in data["results"][-1]["error_message"]
            # 重试次数 1 -> 共调用 2 次
            assert attempts["必挂行"] == 2
            # 并发数受 batch_size=3 限制，且确实发生并行
            assert 2 <= fake_llm.chat.completions.max_in_flight <= 3


@pytest.mark.asyncio
async def test_async_mode_progress_pagination_callback_retry_and_manual_retry() -> None:
    callback_requests: list[tuple[dict[str, str], dict[str, Any]]] = []
    callback_mode = {"fail_first": True}

    async def mock_callback_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        callback_requests.append((dict(request.headers), body))
        if callback_mode["fail_first"] and len(callback_requests) == 1:
            return httpx.Response(500, text="temporary error")
        if not callback_mode["fail_first"]:
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(200, json={"ok": True})

    def llm_handler(kwargs: dict[str, Any]) -> str:
        row = _extract_row_from_kwargs(kwargs)
        if "错" in row.get("内容", ""):
            return json.dumps(
                {
                    "is_valid": False,
                    "errors": [
                        {
                            "field": "内容",
                            "original": "错",
                            "suggestion": "对",
                            "reason": "模拟错别字",
                        }
                    ],
                },
                ensure_ascii=False,
            )
        return '{"is_valid": true, "errors": []}'

    fake_llm = FakeOpenAIClient(llm_handler, delay=0.02)
    mock_cb_client = httpx.AsyncClient(
        transport=httpx.MockTransport(mock_callback_handler)
    )
    app = create_app(
        _make_config(batch_size=2, callback_max_retries=2),
        openai_client=fake_llm,  # type: ignore[arg-type]
        callback_http_client=mock_cb_client,
        auto_create_db=False,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            submit = await client.post(
                "/api/v1/check",
                json={
                    "rows": [
                        {"内容": "这里有错别字1"},
                        {"内容": "完全正确"},
                        {"内容": "这里有错别字2"},
                        {"内容": "正常文本"},
                    ],
                    "mode": "async",
                    "callback_url": "https://callback.example.com/hook",
                    "callback_headers": {"Authorization": "Bearer secret"},
                    "callback_meta": {"business_id": "sheet_001", "operator": "wangwu"},
                },
            )
            assert submit.status_code == 202
            accepted = submit.json()
            task_id = accepted["task_id"]
            assert accepted["status"] == "pending"

            # 轮询等待任务与回调完成
            status_data: dict[str, Any] = {}
            for _ in range(50):
                status_resp = await client.get(f"/api/v1/tasks/{task_id}")
                assert status_resp.status_code == 200
                status_data = status_resp.json()
                if (
                    status_data["status"] == "completed"
                    and status_data["callback"]["status"] == "success"
                ):
                    break
                await asyncio.sleep(0.03)

            assert status_data["status"] == "completed"
            assert status_data["summary"]["progress"] == 100.0
            assert status_data["summary"]["invalid_rows"] == 2
            assert status_data["callback"]["status"] == "success"
            assert status_data["callback"]["attempts"] == 2  # 500 -> 200 自动重试成功

            # 校验回调请求头与透传 callback_meta
            assert len(callback_requests) == 2
            cb_headers, cb_body = callback_requests[-1]
            assert cb_headers.get("authorization") == "Bearer secret"
            assert cb_headers.get("x-task-id") == task_id
            assert cb_body["callback_meta"] == {
                "business_id": "sheet_001",
                "operator": "wangwu",
            }
            assert len(cb_body["results"]) == 4

            # 分页与 only_invalid 筛选
            invalid_page = await client.get(
                f"/api/v1/tasks/{task_id}/results",
                params={"only_invalid": True, "include_raw": True, "page": 1, "page_size": 1},
            )
            assert invalid_page.status_code == 200
            inv_data = invalid_page.json()
            assert inv_data["total"] == 2
            assert len(inv_data["items"]) == 1
            assert inv_data["items"][0]["row_index"] == 0
            assert inv_data["items"][0]["row_data"] == {"内容": "这里有错别字1"}

            # 历史任务列表
            list_resp = await client.get("/api/v1/tasks", params={"mode": "async"})
            assert list_resp.status_code == 200
            assert list_resp.json()["total"] == 1

            # 手动重推回调
            callback_mode["fail_first"] = False
            retry_resp = await client.post(f"/api/v1/tasks/{task_id}/callback/retry")
            assert retry_resp.status_code == 200
            assert retry_resp.json()["status"] == "success"
            assert len(callback_requests) == 3

    await mock_cb_client.aclose()


@pytest.mark.asyncio
async def test_startup_marks_interrupted_tasks_and_enforces_max_rows() -> None:
    cfg = _make_config(max_rows_per_request=2)
    db_manager = DatabaseManager(cfg.database)
    await db_manager.init_tables()
    repo = TaskRepository(db_manager.session_factory)
    await repo.create_task("stale-task-1", "async", [{"内容": "遗留"}])

    count = await repo.mark_interrupted_tasks()
    assert count == 1
    task = await repo.get_task("stale-task-1")
    assert isinstance(task, CheckTask)
    assert task.status == "interrupted"
    await db_manager.close()

    fake_llm = FakeOpenAIClient(lambda _: '{"is_valid": true, "errors": []}')
    app = create_app(cfg, openai_client=fake_llm, auto_create_db=False)  # type: ignore[arg-type]
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/api/v1/check",
                json={"rows": [{"a": "甲"}, {"a": "乙"}, {"a": "丙"}]},
            )
            assert resp.status_code == 400
            not_found = await client.get("/api/v1/tasks/non-existent-id")
            assert not_found.status_code == 404
