"""YAML 配置加载与 Pydantic 校验模块。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote_plus

import yaml
from pydantic import BaseModel, Field, model_validator

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.yaml"
CONFIG_ENV_VAR = "TABLE_WORDS_CONFIG"


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = Field(default=5029, ge=1, le=65535)


class LLMConfig(BaseModel):
    base_url: str
    api_key: str
    model: str
    temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    max_tokens: int = Field(default=16384, gt=0)
    timeout: float = Field(default=120.0, gt=0)
    reasoning_effort: Literal["none", "low"] = "none"
    batch_size: int = Field(default=10, ge=1, le=200)
    max_retries: int = Field(default=2, ge=0, le=10)
    retry_base_delay: float = Field(default=1.0, ge=0.0)
    save_raw_output: bool = False

    @model_validator(mode="before")
    @classmethod
    def _compat_enable_thinking(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        copied = dict(data)
        if "reasoning_effort" not in copied and "enable_thinking" in copied:
            copied["reasoning_effort"] = "low" if copied["enable_thinking"] else "none"
        copied.pop("enable_thinking", None)
        return copied


class DatabaseConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = Field(default=3306, ge=1, le=65535)
    user: str = "root"
    password: str = ""
    database: str = "table_words"
    pool_size: int = Field(default=15, ge=1)
    max_overflow: int = Field(default=25, ge=0)
    url: str | None = None

    @property
    def is_sqlite(self) -> bool:
        return bool(self.url and self.url.startswith("sqlite"))

    @property
    def async_url(self) -> str:
        if self.url:
            return self.url
        encoded_user = quote_plus(self.user)
        encoded_password = quote_plus(self.password)
        return (
            f"mysql+aiomysql://{encoded_user}:{encoded_password}"
            f"@{self.host}:{self.port}/{self.database}?charset=utf8mb4"
        )


class CheckConfig(BaseModel):
    strictness: Literal["loose", "normal", "strict"] = "normal"
    default_ignore_fields: list[str] = Field(default_factory=list)
    default_whitelist_terms: list[str] = Field(default_factory=list)
    default_custom_rules: list[str] = Field(default_factory=list)
    skip_empty_rows: bool = True
    max_rows_per_request: int = Field(default=1000, ge=1)


class CallbackConfig(BaseModel):
    timeout: float = Field(default=15.0, gt=0)
    max_retries: int = Field(default=3, ge=0, le=10)
    retry_delays: list[float] = Field(default_factory=lambda: [2.0, 6.0, 18.0])


class AppConfig(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    llm: LLMConfig
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    check: CheckConfig = Field(default_factory=CheckConfig)
    callback: CallbackConfig = Field(default_factory=CallbackConfig)


def load_config(config_path: str | Path | None = None) -> AppConfig:
    """从 YAML 文件加载并校验应用配置。"""
    resolved_path = Path(
        config_path or os.environ.get(CONFIG_ENV_VAR) or DEFAULT_CONFIG_PATH
    )
    if not resolved_path.is_file():
        raise FileNotFoundError(f"配置文件不存在: {resolved_path}")

    with resolved_path.open("r", encoding="utf-8") as fh:
        raw_data = yaml.safe_load(fh) or {}

    if not isinstance(raw_data, dict):
        raise ValueError(f"配置文件根节点必须为映射对象: {resolved_path}")

    return AppConfig.model_validate(raw_data)
