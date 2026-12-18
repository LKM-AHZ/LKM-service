"""E2EE / MLS 控制面请求体（字段名与桌面端 wire 一致，snake_case）。"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, Field


class KeyPackageIn(BaseModel):
    key_package: str = Field(min_length=1)
    device_id: str = Field(min_length=1, max_length=128)


class ReadyBatchIn(BaseModel):
    account_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)


class BootstrapIn(BaseModel):
    epoch: int = 0
    state_version: int = 1
    meta: dict[str, Any] | None = None


class GroupCommitIn(BaseModel):
    epoch: int = 0
    reason: str | None = Field(default=None, max_length=100)


class WelcomePayload(BaseModel):
    recipient_device_id: str = Field(min_length=1, max_length=128)
    ciphertext: str = Field(min_length=1)
    header: str | None = None
    client_message_id: str | None = Field(default=None, max_length=128)
    meta: dict[str, Any] | None = None


class WelcomeFanoutIn(BaseModel):
    recipient_account_id: uuid.UUID
    payloads: list[WelcomePayload] = Field(min_length=1, max_length=200)


class CommitFanoutIn(BaseModel):
    epoch: int = 0
    ciphertext: str = Field(min_length=1)
    header: str | None = None
    client_message_id: str | None = Field(default=None, max_length=128)
    meta: dict[str, Any] | None = None


class GroupInfoIn(BaseModel):
    group_info: str = Field(min_length=1)
    ratchet_tree: str | None = None
    epoch: int = 0


class ReshareIn(BaseModel):
    chat_room_id: str | None = Field(default=None, max_length=64)
    group_id: str | None = Field(default=None, max_length=200)
    target_account_id: uuid.UUID | None = None
    target_device_id: str | None = Field(default=None, max_length=128)
    epoch: int = 0
    reason: str | None = Field(default=None, max_length=100)


class GroupResetIn(BaseModel):
    new_epoch: int = 0
    state_version: int = 0
    reason: str | None = Field(default=None, max_length=100)


class MlsCiphertext(BaseModel):
    ciphertext: str = Field(min_length=1, max_length=4 * 1024 * 1024)
    header: str | None = Field(default=None, max_length=256 * 1024)
    epoch: int = Field(ge=0)


class FanoutPayload(BaseModel):
    encryption_meta: MlsCiphertext
    client_message_id: str = Field(min_length=1, max_length=128)


class MessageFanoutIn(BaseModel):
    room_id: str = Field(min_length=1, max_length=200)
    payload: FanoutPayload
