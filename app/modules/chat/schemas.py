"""聊天业务面请求体（裸 JSON 直出，字段名与桌面端一致）。"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from pydantic import BaseModel, Field, model_validator


class UidResolveRequest(BaseModel):
    account_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)


class ProfileResolveRequest(BaseModel):
    chat_uids: list[str] = Field(default_factory=list, max_length=200)
    account_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def _at_least_one(self) -> ProfileResolveRequest:
        if not self.chat_uids and not self.account_ids:
            raise ValueError("chat_uids 与 account_ids 至少提供一个")
        return self


class IndexMessageIn(BaseModel):
    """客户端同步到本地的单条消息（明文，E2EE 房间不上报）。"""

    room_id: str = Field(min_length=1, max_length=64)
    message_id: str = Field(min_length=1, max_length=128)
    sender_uid: str | None = Field(default=None, max_length=64)
    content: str = Field(default="", max_length=100_000)
    sent_at: datetime.datetime
    message: dict[str, object]
    room: dict[str, object] | None = None


class MessagesIndexIn(BaseModel):
    messages: list[IndexMessageIn] = Field(min_length=1, max_length=500)


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    color: str | None = Field(default=None, max_length=32)
    icon: str | None = Field(default=None, max_length=200)
    order: int = 0


class GroupPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    color: str | None = Field(default=None, max_length=32)
    icon: str | None = Field(default=None, max_length=200)
    order: int | None = None


class RoomGroupIn(BaseModel):
    group_id: uuid.UUID | None = None


class MemberStateIn(BaseModel):
    notify_level: int | None = Field(default=None, ge=0, le=3)
    break_until: datetime.datetime | None = None
    nick: str | None = Field(default=None, max_length=100)


class TimeoutIn(BaseModel):
    timeout_until: datetime.datetime


class MemberRoleIn(BaseModel):
    """升降级管理员；群主只能经转让产生，不在可直接任命的取值里。"""

    role: str = Field(pattern=r"^(admin|member)$")


class AnnouncementIn(BaseModel):
    """群公告；空串等同撤下。长度上限由服务端再校验一次。"""

    announcement: str = Field(default="", max_length=2000)


class MuteAllIn(BaseModel):
    """全员禁言开关。"""

    enabled: bool


class MlsDeviceJoinIn(BaseModel):
    """``POST /chat/rooms/{room_id}/devices/me/joined`` 的请求体。"""

    mls_device_id: str = Field(min_length=1, max_length=128)
    epoch: int = 0


class InviteCreateRequest(BaseModel):
    # 房间 topic id 的字符集；邀请里只存字符串，越界输入没有合法用途。
    room_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    user_id: uuid.UUID
    role: int = 0
    room_name: str | None = Field(default=None, max_length=200)


class ChatReportRequest(BaseModel):
    room_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    # 桌面消息 id 形如 `<topic>:<seq>`，也接受服务端不透明 id。
    message_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_:.-]+$")
    reason: str = Field(min_length=1, max_length=500)
    detail: str | None = Field(default=None, max_length=1000)


class ChatBanRequest(BaseModel):
    # 不传 = 永久；传了但已过去 = 写入一条已失效记录（便于审计）。
    until: datetime.datetime | None = None
    reason: str = Field(default="", max_length=200)


class ChatPinIn(BaseModel):
    """置顶请求；桌面发 ``expires_at`` 的 epoch 毫秒，也可传 ISO 字符串。"""

    message_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_:.-]+$")
    expires_at: int | datetime.datetime | None = None
    # 桌面用当前消息快照填充，读端直接回放；缺省时只剩 id。
    message: dict[str, Any] | None = None


class ChatSendIn(BaseModel):
    client_msg_id: str = Field(min_length=1, max_length=128)
    kind: str = Field(
        default="message",
        pattern=r"^(message|reaction|edit|pin|thread|forward|mention)$",
    )
    payload: dict[str, Any]


class ChatPlaceholderIn(BaseModel):
    kind: str = Field(pattern=r"^(uploading|streaming)$")


class ChatSyncIn(BaseModel):
    cursors: dict[str, int] = Field(max_length=100)

    @model_validator(mode="after")
    def valid_cursors(self) -> ChatSyncIn:
        if any(
            not 0 < len(room) <= 64 or seq < 0 for room, seq in self.cursors.items()
        ):
            raise ValueError("Invalid room sequence cursor")
        return self


class ChatReadIn(BaseModel):
    seq: int = Field(ge=0)


class ChatRoomIn(BaseModel):
    public: dict[str, Any] = Field(default_factory=dict)
    peer_id: str | None = Field(default=None, min_length=1, max_length=64)


class ChatSubscribeIn(BaseModel):
    client_id: str = Field(min_length=1, max_length=128)


class ChatRoomPatch(BaseModel):
    public: dict[str, Any]
