"""问卷域 ORM：问卷与作答。

问题/选项以 JSONB 内嵌（与 Solar SnSurvey 线格式一致，问题 id 由服务端生成）；
每个账号对每份问卷最多一条作答记录。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import (
    Base,
    SoftDeleteMixin,
    UTCDateTime,
    UUIDPrimaryKeyMixin,
    now_iso,
)

#: 问卷状态（与 SnSurveyStatus 一致）。
SURVEY_DRAFT = 0
SURVEY_PUBLISHED = 1
SURVEY_ARCHIVED = 2


class Survey(UUIDPrimaryKeyMixin, SoftDeleteMixin, Base):
    __tablename__: str = "surveys"
    __table_args__: tuple[Any, ...] = (
        Index("ix_surveys_organization_created", "organization_id", "created_at"),
        Index("ix_surveys_account_created", "account_id", "created_at"),
    )

    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("organizations.id"), nullable=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ended_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    published_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    notify_subscribers: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    is_anonymous: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    hide_results: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    questions: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    attachments: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class SurveyAnswer(UUIDPrimaryKeyMixin, SoftDeleteMixin, Base):
    __tablename__: str = "survey_answers"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint(
            "survey_id", "account_id", name="uq_survey_answers_slot"
        ),
        Index("ix_survey_answers_survey", "survey_id"),
    )

    survey_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("surveys.id"), nullable=False
    )
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    #: ``{question_id: value}``，value 为选项 id / 选项 id 列表 / 布尔 / 数值 / 文本。
    answer: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )
