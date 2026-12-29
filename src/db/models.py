"""SQLAlchemy 2.0 ORM 表模型定义。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import DATETIME as MySQLDateTime
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

DATETIME_COL = MySQLDateTime(fsp=3).with_variant(DateTime(), "sqlite")
BIGINT_PK = BigInteger().with_variant(Integer(), "sqlite")


def utc_now() -> datetime:
    """返回去掉 tzinfo 的 UTC 当前时间，兼容 MySQL DATETIME(3) 与 SQLite。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class CheckTask(Base):
    __tablename__ = "check_tasks"
    __table_args__ = (Index("idx_tasks_status_created", "status", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")

    total_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    valid_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    invalid_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    options_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    callback_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    callback_headers_json: Mapped[dict[str, str] | None] = mapped_column(
        JSON, nullable=True
    )
    callback_meta_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True
    )
    callback_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="none"
    )
    callback_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    callback_last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DATETIME_COL, nullable=False, default=utc_now
    )
    started_at: Mapped[datetime | None] = mapped_column(DATETIME_COL, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DATETIME_COL, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DATETIME_COL, nullable=False, default=utc_now, onupdate=utc_now
    )

    rows: Mapped[list["CheckTaskRow"]] = relationship(
        back_populates="task", cascade="all, delete-orphan"
    )


class CheckTaskRow(Base):
    __tablename__ = "check_task_rows"
    __table_args__ = (
        UniqueConstraint("task_id", "row_index", name="uk_task_row"),
        Index("idx_task_valid", "task_id", "is_valid"),
    )

    id: Mapped[int] = mapped_column(BIGINT_PK, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("check_tasks.id", ondelete="CASCADE"),
        nullable=False,
    )
    row_index: Mapped[int] = mapped_column(Integer, nullable=False)
    row_data_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)

    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    is_valid: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    errors_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    raw_llm_output: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DATETIME_COL, nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DATETIME_COL, nullable=False, default=utc_now, onupdate=utc_now
    )

    task: Mapped[CheckTask] = relationship(back_populates="rows")
