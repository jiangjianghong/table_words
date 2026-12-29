"""异步 Webhook 回调分发器，支持指数退避重试与状态落库。"""

from __future__ import annotations

import asyncio
import logging

import httpx

from src.config import CallbackConfig
from src.db.repository import TaskRepository
from src.schemas.check import CallbackInfo, CallbackPayload

logger = logging.getLogger(__name__)


class CallbackDispatcher:
    def __init__(
        self,
        callback_cfg: CallbackConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.cfg = callback_cfg
        self._owns_client = http_client is None
        self.client = http_client or httpx.AsyncClient(timeout=callback_cfg.timeout)

    def _retry_delay_for_attempt(self, retry_index: int) -> float:
        delays = self.cfg.retry_delays
        if not delays:
            return 0.0
        if retry_index < len(delays):
            return max(0.0, float(delays[retry_index]))
        return max(0.0, float(delays[-1]))

    async def dispatch(
        self,
        *,
        task_id: str,
        callback_url: str,
        payload: CallbackPayload,
        callback_headers: dict[str, str] | None,
        repo: TaskRepository,
    ) -> CallbackInfo:
        """发送回调请求并在失败时按配置退避重试。"""
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if callback_headers:
            headers.update(callback_headers)
        headers["X-Task-Id"] = task_id

        body = payload.model_dump(mode="json")
        max_attempts = self.cfg.max_retries + 1
        last_error: str | None = None

        for attempt in range(1, max_attempts + 1):
            try:
                response = await self.client.post(
                    callback_url,
                    json=body,
                    headers=headers,
                )
                if 200 <= response.status_code < 300:
                    await repo.update_callback_status(
                        task_id,
                        status="success",
                        attempts=attempt,
                        last_error=None,
                    )
                    return CallbackInfo(
                        url=callback_url,
                        status="success",
                        attempts=attempt,
                        last_error=None,
                    )
                last_error = f"HTTP {response.status_code}: {response.text[:300]}"
            except Exception as exc:  # noqa: BLE001
                last_error = f"{type(exc).__name__}: {exc}"

            logger.warning(
                "任务 %s 回调失败 (attempt=%d/%d, url=%s): %s",
                task_id,
                attempt,
                max_attempts,
                callback_url,
                last_error,
            )
            await repo.update_callback_status(
                task_id,
                status="pending" if attempt < max_attempts else "failed",
                attempts=attempt,
                last_error=last_error,
            )
            if attempt < max_attempts:
                delay = self._retry_delay_for_attempt(attempt - 1)
                if delay > 0:
                    await asyncio.sleep(delay)

        return CallbackInfo(
            url=callback_url,
            status="failed",
            attempts=max_attempts,
            last_error=last_error,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self.client.aclose()
