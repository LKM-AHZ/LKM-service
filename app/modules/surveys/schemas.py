"""问卷域入参。

桌面有两个编辑器：旧版用 camelCase（``endedAt`` / ``isRequired``），创作者版用
snake_case。两种写法都要接受，故用 ``AliasChoices`` + ``populate_by_name``。
"""

from __future__ import annotations

import datetime
from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class OptionIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str | None = None
    label: str = ""
    description: str | None = None
    order: int = 0


class QuestionIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str | None = None
    type: int = 0
    options: list[OptionIn] | None = None
    title: str = ""
    description: str | None = None
    order: int = 0
    is_required: bool = Field(
        default=False,
        validation_alias=AliasChoices("is_required", "isRequired"),
    )
    max_selections: int | None = Field(
        default=None,
        validation_alias=AliasChoices("max_selections", "maxSelections"),
    )
    max_length: int | None = Field(
        default=None,
        validation_alias=AliasChoices("max_length", "maxLength"),
    )
    min_value: float | None = Field(
        default=None,
        validation_alias=AliasChoices("min_value", "minValue"),
    )
    max_value: float | None = Field(
        default=None,
        validation_alias=AliasChoices("max_value", "maxValue"),
    )
    attachments: list[str] = Field(default_factory=list)


class SurveyPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    title: str | None = None
    description: str | None = None
    ended_at: datetime.datetime | None = Field(
        default=None,
        validation_alias=AliasChoices("ended_at", "endedAt"),
    )
    clear_ended_at: bool = False
    notify_subscribers: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "notify_subscribers", "notifySubscribers"
        ),
    )
    is_anonymous: bool = Field(
        default=False,
        validation_alias=AliasChoices("is_anonymous", "isAnonymous"),
    )
    hide_results: bool = Field(
        default=False,
        validation_alias=AliasChoices("hide_results", "hideResults"),
    )
    questions: list[QuestionIn] = Field(default_factory=list)
    attachments: list[str] = Field(default_factory=list)


class AnswerPayload(BaseModel):
    answer: dict[str, Any] = Field(default_factory=dict)
