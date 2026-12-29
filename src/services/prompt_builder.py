"""Prompt 构建、偏好合并与待检字段过滤逻辑。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from src.config import CheckConfig
from src.schemas.check import CheckOptions, StrictnessLevel

_TEXT_CHAR_PATTERN = re.compile(r"[\u4e00-\u9fffA-Za-z]")

_STRICTNESS_DESCRIPTIONS: dict[StrictnessLevel, str] = {
    "loose": (
        "宽松模式（loose）：仅报告极其明显、毫无疑义的错别字或漏字/多字，"
        "对口语化表达、专业缩略语及存疑词一律放行。"
    ),
    "normal": (
        "标准模式（normal）：准确检出同音字错误、形近字错误、常见错别字、"
        "明显漏字或多字；忽略正常的专有名词、简称及标点风格差异。"
    ),
    "strict": (
        "严格模式（strict）：除了错别字、同音/形近字、漏字/多字外，"
        "也检出疑似错字、明显搭配不当或用词不规范之处。"
    ),
}


@dataclass
class EffectiveCheckOptions:
    strictness: StrictnessLevel = "normal"
    ignore_fields: list[str] = field(default_factory=list)
    whitelist_terms: list[str] = field(default_factory=list)
    custom_rules: list[str] = field(default_factory=list)
    skip_empty_rows: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "strictness": self.strictness,
            "ignore_fields": list(self.ignore_fields),
            "whitelist_terms": list(self.whitelist_terms),
            "custom_rules": list(self.custom_rules),
            "skip_empty_rows": self.skip_empty_rows,
        }


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in items:
        item = raw.strip()
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def merge_options(
    global_cfg: CheckConfig,
    req_options: CheckOptions | None,
) -> EffectiveCheckOptions:
    """合并全局默认配置与单次请求级偏好。"""
    if req_options is None:
        return EffectiveCheckOptions(
            strictness=global_cfg.strictness,
            ignore_fields=_dedupe_preserve_order(global_cfg.default_ignore_fields),
            whitelist_terms=_dedupe_preserve_order(global_cfg.default_whitelist_terms),
            custom_rules=_dedupe_preserve_order(global_cfg.default_custom_rules),
            skip_empty_rows=global_cfg.skip_empty_rows,
        )

    return EffectiveCheckOptions(
        strictness=req_options.strictness or global_cfg.strictness,
        ignore_fields=_dedupe_preserve_order(
            [*global_cfg.default_ignore_fields, *req_options.ignore_fields]
        ),
        whitelist_terms=_dedupe_preserve_order(
            [*global_cfg.default_whitelist_terms, *req_options.whitelist_terms]
        ),
        custom_rules=_dedupe_preserve_order(
            [*global_cfg.default_custom_rules, *req_options.custom_rules]
        ),
        skip_empty_rows=global_cfg.skip_empty_rows,
    )


def filter_row_for_check(
    row: dict[str, Any],
    ignore_fields: list[str],
    skip_empty: bool = True,
) -> dict[str, str]:
    """过滤忽略字段、空值与纯数字/符号字段，返回待检字段字典。"""
    ignored = set(ignore_fields)
    filtered: dict[str, str] = {}

    for key, value in row.items():
        field_name = str(key)
        if field_name in ignored:
            continue
        if value is None or isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            continue
        if isinstance(value, str):
            text = value.strip()
        else:
            text = json.dumps(value, ensure_ascii=False)

        if skip_empty and (not text or not _TEXT_CHAR_PATTERN.search(text)):
            continue
        filtered[field_name] = text

    return filtered


def build_messages(
    filtered_row: dict[str, str],
    options: EffectiveCheckOptions,
) -> list[dict[str, str]]:
    """构造发送给 LLM 的 System / User 消息列表。"""
    strictness_desc = _STRICTNESS_DESCRIPTIONS[options.strictness]
    rules_lines = [
        "你是一名严谨的中文表格文本校对专家，负责检查单行表格 JSON 数据中的错别字。",
        "输入为一个 JSON 对象，键（key）是表格列名，值（value）是该单元格的文本内容。",
        "请结合列名与整行上下文语义，逐个字段检查是否存在错别字、同音别字、形近错字、漏字或多字。",
        f"校验严格度：{strictness_desc}",
    ]

    if options.whitelist_terms:
        terms = "、".join(options.whitelist_terms)
        rules_lines.append(
            f"专有名词/白名单（以下词语视为正确，切勿报错）：{terms}"
        )

    if options.custom_rules:
        custom_block = "\n".join(f"- {rule}" for rule in options.custom_rules)
        rules_lines.append(f"额外自定义校验规则：\n{custom_block}")

    rules_lines.extend(
        [
            "输出要求：",
            "1. 只返回合法的 JSON 对象，不要包含任何 Markdown 代码块或额外解释文字。",
            "2. 返回格式严格如下：",
            '   {"is_valid": true, "errors": []}',
            "   或存在错别字时：",
            '   {"is_valid": false, "errors": [{"field": "列名", "original": "错误原文片段", "suggestion": "正确写法", "reason": "简明扼要的错误原因"}]}',
            "3. errors 中的 field 必须严格来自输入 JSON 的键名，不得编造不存在的字段。",
            "4. 若未发现错别字，is_valid 必须为 true 且 errors 必须为空数组 []。",
            "5. 若某字段存在多处错别字，可在 errors 中分别列出多条记录。",
        ]
    )

    user_content = (
        "请校验以下单行表格数据中的错别字，并严格按 JSON 格式返回结果：\n"
        f"{json.dumps(filtered_row, ensure_ascii=False)}"
    )

    return [
        {"role": "system", "content": "\n".join(rules_lines)},
        {"role": "user", "content": user_content},
    ]
