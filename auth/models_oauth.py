"""第三方 OAuth 客户端、授权码与授权记录（auth 库）。

表由 ``auth_metadata.create_all()`` 带出（auth 基线通道），刻意不建业务库镜像：
授权代表的是 auth 会话，跟着 ``refresh_tokens`` 走。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import JSON, Boolean, ForeignKey, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from auth.db.base import AuthBase
from core.db.base import UTCDateTime, UUIDPrimaryKeyMixin, now_iso


class OAuthClient(UUIDPrimaryKeyMixin, AuthBase):
    """已注册的第三方客户端（client_id 即桌面看到的 slug）。"""

    __tablename__: str = "oauth_clients"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("client_id", name="uq_oauth_clients_client_id"),
    )

    client_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    website: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # 业务库 files 的裸 uuid（授权应用图标）；auth 库不建物理外键。
    picture_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    redirect_uris: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    # ponytail: 共享密钥明文入库——Connect 的 HMAC 与 confidential 客户端都要用它
    # 重算/比对；只存哈希就验证不了签名。库被读穿已等于会话失守，先接受这个上限；
    # 要更强就加 KMS 信封加密，改这一个列。
    secret: Mapped[str | None] = mapped_column(String(128), nullable=True)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class OAuthAuthCode(UUIDPrimaryKeyMixin, AuthBase):
    """一次授权码（只存哈希，单次使用，5 分钟有效）。"""

    __tablename__: str = "oauth_auth_codes"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("code_hash", name="uq_oauth_auth_codes_code_hash"),
    )

    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    client_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    redirect_uri: Mapped[str] = mapped_column(String(500), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    code_challenge: Mapped[str | None] = mapped_column(String(128), nullable=True)
    code_challenge_method: Mapped[str | None] = mapped_column(
        String(10), nullable=True
    )
    # 发起授权的登录会话（refresh token id）：换码后签发的 OAuth 会话挂在该会话下，
    # 桌面「会话」页因此能展示 children。授权页无会话信息时为空。
    parent_session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, nullable=True
    )
    expires_at: Mapped[datetime.datetime] = mapped_column(UTCDateTime, nullable=False)
    consumed_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class OAuthGrant(UUIDPrimaryKeyMixin, AuthBase):
    """用户对客户端的长期授权（授权页每次同意后 upsert）。"""

    __tablename__: str = "oauth_grants"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("user_id", "client_id", name="uq_oauth_grants_user_client"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    client_id: Mapped[str] = mapped_column(String(64), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )
