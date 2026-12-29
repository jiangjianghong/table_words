"""AsyncOpenAI 客户端封装、并发控制、重试与结构化结果解析。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

from openai import AsyncOpenAI

from src.config import LLMConfig
from src.schemas.check import FieldError
from src.services.prompt_builder import EffectiveCheckOptions, build_messages

logger = logging.getLogger(__name__)

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", flags=re.DOTALL | re.IGNORECASE)


class LLMParseError(ValueError):
    """模型输出无法解析为约定 JSON 结构时抛出。"""


@dataclass
class LLMCheckResult:
    is_valid: bool
    errors: list[FieldError]
    latency_ms: int
    retry_count: int
    raw_output: str | None = None


def _strip_thinking_and_fences(raw_text: str) -> str:
    cleaned = _THINK_BLOCK_RE.sub("", raw_text).strip()
    fence_match = _CODE_FENCE_RE.search(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    return cleaned


def _extract_json_object(text: str) -> dict[str, Any]:
    cleaned = _strip_thinking_and_fences(text)
    if not cleaned:
        raise LLMParseError("模型返回内容为空")

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        candidate = cleaned[start : end + 1]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError as exc:
            raise LLMParseError(f"模型输出 JSON 解析失败: {exc}") from exc

    raise LLMParseError("模型输出中未找到合法的 JSON 对象")


def parse_llm_response(
    raw_text: str,
    valid_fields: set[str],
) -> tuple[bool, list[FieldError]]:
    """解析模型返回并执行字段一致性校验与归一化。"""
    data = _extract_json_object(raw_text)
    raw_errors = data.get("errors")
    if raw_errors is None:
        raw_errors = []
    if not isinstance(raw_errors, list):
        raise LLMParseError("模型返回字段 errors 必须为数组")

    normalized_errors: list[FieldError] = []
    for item in raw_errors:
        if not isinstance(item, dict):
            continue
        field_name = str(item.get("field", "")).strip()
        if not field_name or field_name not in valid_fields:
            logger.debug("过滤模型幻觉字段或空字段: %r", field_name)
            continue
        original = str(item.get("original", "")).strip()
        suggestion = str(item.get("suggestion", "")).strip()
        reason = str(item.get("reason", "")).strip() or "疑似存在错别字"
        normalized_errors.append(
            FieldError(
                field=field_name,
                original=original,
                suggestion=suggestion,
                reason=reason,
            )
        )

    is_valid = len(normalized_errors) == 0
    return is_valid, normalized_errors


class LLMClient:
    def __init__(
        self,
        llm_cfg: LLMConfig,
        openai_client: AsyncOpenAI | None = None,
    ) -> None:
        self.cfg = llm_cfg
        self._owns_client = openai_client is None
        self.client = openai_client or AsyncOpenAI(
            base_url=llm_cfg.base_url,
            api_key=llm_cfg.api_key,
            timeout=llm_cfg.timeout,
        )
        self._semaphore = asyncio.Semaphore(llm_cfg.batch_size)

    async def check_row(
        self,
        filtered_row: dict[str, str],
        options: EffectiveCheckOptions,
    ) -> LLMCheckResult:
        """在全局并发信号量限制下校验单行数据，失败自动退避重试。"""
        messages = build_messages(filtered_row, options)
        valid_fields = set(filtered_row.keys())
        max_attempts = self.cfg.max_retries + 1
        last_error: Exception | None = None
        started = time.perf_counter()

        async with self._semaphore:
            for attempt in range(max_attempts):
                try:
                    response = await self.client.chat.completions.create(
                        model=self.cfg.model,
                        messages=messages,  # type: ignore[arg-type]
                        temperature=self.cfg.temperature,
                        max_tokens=self.cfg.max_tokens,
                        reasoning_effort=self.cfg.reasoning_effort,
                    )
                    content = ""
                    if response.choices and response.choices[0].message:
                        content = response.choices[0].message.content or ""
                    is_valid, errors = parse_llm_response(content, valid_fields)
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    return LLMCheckResult(
                        is_valid=is_valid,
                        errors=errors,
                        latency_ms=latency_ms,
                        retry_count=attempt,
                        raw_output=content if self.cfg.save_raw_output else None,
                    )
                except Exception as exc:  # noqa: BLE001
                    last_error = exc
                    logger.warning(
                        "LLM 单行校验失败 (attempt=%d/%d): %s",
                        attempt + 1,
                        max_attempts,
                        exc,
                    )
                    if attempt < max_attempts - 1 and self.cfg.retry_base_delay > 0:
                        await asyncio.sleep(self.cfg.retry_base_delay * (2**attempt))

        assert last_error is not None
        raise last_error

    async def close(self) -> None:
        if self._owns_client:
            await self.client.close()
