"""跨模块共享的**契约**类型（DTO）。

本包合并了两类契约（原 ``app/contracts/`` 与 ``core/contracts.py``）：

**1. 业务域公开输出契约**（``comment`` / ``content`` / ``feed`` / ``search`` 子模块）

只放被两个及以上业务域同时消费、且属于某一域**公开输出契约**的类型：它们既不能留在
提供方（消费方 import 它就会触发跨模块依赖），也不该由消费方各写一份（形态会漂移）。
业务规则、仓储、ORM 一律不进本包。

**2. 跨包身份契约**（本模块直接导出）

纯数据模型（无 auth 内部依赖）。这些类型原先定义在 auth 侧（``auth.deps.CurrentUser``
/ ``auth.schemas`` / ``auth.snapshot``），被业务侧大量用作类型标注与 DTO 组装——为一个
纯 Pydantic 类型去 import auth 会把 auth 的 DB/security 整链拉进 app 进程。故下沉到
共享契约层，auth 侧改为重导出。
"""

from __future__ import annotations

import datetime
import re
import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any, ClassVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator


class ProfileRole(StrEnum):
    MEMBER = "member"
    ADMIN = "admin"


def _validate_password(v: str) -> str:
    if len(v) < 6:
        raise ValueError("Password must be at least 6 characters")
    return v


Password = Annotated[str, AfterValidator(_validate_password)]


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _validate_email_preserve_case(v: str) -> str:
    """
    校验邮箱格式但大小写绝对敏感。
    Pydantic 内置 ``EmailStr`` 会把 domain 强制转小写，违背本项目「存储原值 + 精确匹配」
    的大小写绝对敏感约定，故此处自定义：仅去首尾空白 + 宽松格式校验，不做任何小写转换。
    """
    v = v.strip()
    if not _EMAIL_RE.match(v):
        raise ValueError("Invalid email format")
    return v


RawEmail = Annotated[str, AfterValidator(_validate_email_preserve_case)]


class ContactLink(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    icon: str | None = Field(default=None, max_length=100)
    url: str | None = Field(default=None, max_length=2048)

    @field_validator("url")
    @classmethod
    def safe_url(cls, value: str | None) -> str | None:
        if value and (
            "\\" in value
            or (
                not (value.startswith("/") and not value.startswith("//"))
                and not value.lower().startswith(("http://", "https://"))
            )
        ):
            raise ValueError("Contact link URL must be http(s) or a relative path")
        return value


class ProfileInfo(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(from_attributes=True)

    user_id: uuid.UUID | None = None
    username: str | None = None
    nickname: str | None = None
    avatar: str | None = None
    role: str = ProfileRole.MEMBER
    contact_links: list[ContactLink] = Field(default_factory=list)


class ProfileUpdate(BaseModel):
    # 上界与 profiles.nickname 列（String(100)）一致；对外的展示用户名
    nickname: str | None = Field(None, max_length=100)
    avatar: str | None = None
    contact_links: list[ContactLink] | None = Field(default=None, max_length=20)


class CurrentUser(BaseModel):
    """从已验证的 JWT 访问令牌中提取的用户信息（鉴权依赖的返回值契约）。"""

    id: uuid.UUID
    account_level: str
    role: str
    active_roles: tuple[str, ...] | None = None
    permissions: tuple[str, ...] = ()
    email: str | None = None
    phone: str | None = None
    # 业务进程拿不到 email/phone（seam 只回裁决结论），激活页需要「是否已绑定已验证
    # 联系方式」这一布尔真值，因此由 auth 侧裁决一并返回。
    has_verified_contact: bool = False
    activated_at: datetime.datetime | None = None


#: 快照冻结字段（DB/wire/缓存三源同构）。必填——缺任一键即判畸形。
USER_SNAPSHOT_FIELDS: tuple[str, ...] = (
    "user_id",
    "username",
    "display_name",
    "avatar",
    "role",
    "account_level",
    "banned",
    "nickname",
)

#: 后加的快照字段：旧缓存 / 旧 AUTH 进程的 wire 不带这些键，读取侧取默认值，**不**判畸形。
USER_SNAPSHOT_OPTIONAL_FIELDS: tuple[str, ...] = (
    "bio",
    "active_badge",
    "activated_at",
)

#: 可选字段缺键时的默认值（旧缓存 / 旧 AUTH wire 兼容）。
USER_SNAPSHOT_OPTIONAL_DEFAULTS: dict[str, Any] = {
    "bio": "",
    "active_badge": None,
    "activated_at": None,
}


@dataclass(frozen=True)
class UserSnapshot:
    """
    业务侧固定身份读模型。不含 email/phone/凭证 等 PII/敏感列。
    """

    user_id: uuid.UUID
    username: str
    display_name: str
    avatar: str | None
    role: str | None
    account_level: str
    banned: bool
    nickname: str | None
    bio: str = ""
    # 用户选中的展示徽章（SnAccountBadge 形状）与账号激活时刻；两者都是可选增量。
    active_badge: dict[str, Any] | None = None
    activated_at: datetime.datetime | None = None


@dataclass(frozen=True)
class UserManagementItem:
    """
    后台管理面用户行：管理列(id/username/account_level/is_locked/created_at)恒定。
    """

    id: uuid.UUID
    username: str
    account_level: str
    is_locked: bool
    created_at: datetime.datetime
    # PII（默认隐藏；include_pii=True 才填充）
    email: str | None = None
    phone: str | None = None


def profile_info_from_snap(snap: UserSnapshot) -> ProfileInfo | None:
    """
    快照缝 → ``ProfileInfo`` DTO（blog/articles 组装作者资料时脱离直读 Profile）。
    """
    if snap.role is None:
        return None
    try:
        role = ProfileRole(snap.role)
    except ValueError:
        role = ProfileRole.MEMBER
    return ProfileInfo(
        username=snap.username,
        nickname=snap.nickname,
        avatar=snap.avatar,
        role=role,
    )
