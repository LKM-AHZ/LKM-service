"""聊天业务面请求体（裸 JSON 直出，字段名与桌面端一致）。"""

from __future__ import annotations

import datetime
import uuid

from pydantic import BaseModel, Field


class UidResolveRequest(BaseModel):
    account_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)


class ProfileResolveRequest(BaseModel):
    tinode_uids: list[str] = Field(min_length=1, max_length=200)


class InviteCreateRequest(BaseModel):
    # Tinode topic id 的字符集；邀请里只存字符串，越界输入没有合法用途。
    room_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    user_id: uuid.UUID
    role: int = 0
    room_name: str | None = Field(default=None, max_length=200)


class ChatReportRequest(BaseModel):
    room_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    # 桌面消息 id 形如 `<topic>:<seq>`，也接受服务端不透明 id。
    message_id: str = Field(
        min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_:.-]+$"
    )
    reason: str = Field(min_length=1, max_length=500)
    detail: str | None = Field(default=None, max_length=1000)


class ChatBanRequest(BaseModel):
    # 不传 = 永久；传了但已过去 = 写入一条已失效记录（便于审计）。
    until: datetime.datetime | None = None
    reason: str = Field(default="", max_length=200)
