"""配置加载、Prompt 构建、字段过滤与 LLM 输出解析单元测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.config import CheckConfig, LLMConfig, load_config
from src.schemas.check import CheckOptions
from src.services.llm_client import LLMParseError, parse_llm_response
from src.services.prompt_builder import (
    build_messages,
    filter_row_for_check,
    merge_options,
)


def test_llm_config_reasoning_effort_default_and_compat() -> None:
    cfg = LLMConfig(base_url="http://localhost:8000/v1", api_key="k", model="m")
    assert cfg.reasoning_effort == "none"

    cfg_low = LLMConfig(
        base_url="http://localhost:8000/v1",
        api_key="k",
        model="m",
        reasoning_effort="low",
    )
    assert cfg_low.reasoning_effort == "low"

    compat_true = LLMConfig(
        base_url="http://localhost:8000/v1",
        api_key="k",
        model="m",
        enable_thinking=True,  # type: ignore[call-arg]
    )
    assert compat_true.reasoning_effort == "low"

    compat_false = LLMConfig(
        base_url="http://localhost:8000/v1",
        api_key="k",
        model="m",
        enable_thinking=False,  # type: ignore[call-arg]
    )
    assert compat_false.reasoning_effort == "none"


def test_load_config_from_yaml(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
server:
  host: "127.0.0.1"
  port: 8000
llm:
  base_url: "http://example.com/v1"
  api_key: "sk-test"
  model: "qwen3.5-122b-a10b"
  reasoning_effort: "low"
  batch_size: 4
database:
  host: "127.0.0.1"
  port: 3306
  user: "root"
  password: "p@ss/word"
  database: "table_words"
""".strip(),
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    assert cfg.server.port == 8000
    assert cfg.llm.reasoning_effort == "low"
    assert cfg.llm.batch_size == 4
    assert "p%40ss%2Fword" in cfg.database.async_url


def test_merge_options_and_filter_row() -> None:
    global_cfg = CheckConfig(
        strictness="normal",
        default_ignore_fields=["编号", "备注"],
        default_whitelist_terms=["智算中心"],
        default_custom_rules=["忽略标点差异"],
    )
    req_opt = CheckOptions(
        strictness="strict",
        ignore_fields=["备注", "序号"],
        whitelist_terms=["智算中心", "数仓"],
        custom_rules=["关注公文形近字"],
    )
    merged = merge_options(global_cfg, req_opt)
    assert merged.strictness == "strict"
    assert merged.ignore_fields == ["编号", "备注", "序号"]
    assert merged.whitelist_terms == ["智算中心", "数仓"]
    assert merged.custom_rules == ["忽略标点差异", "关注公文形近字"]

    row = {
        "编号": "XM-001",
        "项目名称": "智慧城市建社方案",
        "金额": 12000,
        "日期": "2026-12-28",
        "空值": "   ",
        "标记": True,
        "说明": None,
        "备注": "跳过字段",
    }
    filtered = filter_row_for_check(row, merged.ignore_fields, skip_empty=True)
    assert filtered == {"项目名称": "智慧城市建社方案"}

    messages = build_messages(filtered, merged)
    assert len(messages) == 2
    assert "strict" in messages[0]["content"]
    assert "智算中心、数仓" in messages[0]["content"]
    assert "关注公文形近字" in messages[0]["content"]
    assert "智慧城市建社方案" in messages[1]["content"]


def test_parse_llm_response_strips_think_and_fences() -> None:
    raw = """
<think>
检查字段“项目名称”和“备注”……
</think>
```json
{
  "is_valid": false,
  "errors": [
    {"field": "项目名称", "original": "建社", "suggestion": "建设", "reason": "同音错别字"},
    {"field": "不存在的列", "original": "xxx", "suggestion": "yyy", "reason": "幻觉字段"}
  ]
}
```
"""
    is_valid, errors = parse_llm_response(raw, {"项目名称", "备注"})
    assert is_valid is False
    assert len(errors) == 1
    assert errors[0].field == "项目名称"
    assert errors[0].suggestion == "建设"


def test_parse_llm_response_normalizes_is_valid_when_only_hallucination() -> None:
    raw = '{"is_valid": false, "errors": [{"field": "假字段", "original": "a", "suggestion": "b", "reason": "r"}]}'
    is_valid, errors = parse_llm_response(raw, {"真实字段"})
    assert is_valid is True
    assert errors == []


def test_parse_llm_response_invalid_json_raises() -> None:
    with pytest.raises(LLMParseError):
        parse_llm_response("这不是合法 JSON", {"项目名称"})
