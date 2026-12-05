from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from auth.db.base import AuthBase
from core.db.base import UTCDateTime, UUIDPrimaryKeyMixin, now_iso


class RefreshToken(UUIDPrimaryKeyMixin, AuthBase):
    __tablename__: str = "refresh_tokens"
    __table_args__: tuple[Any, ...] = (
        Index("ix_refresh_tokens_user_revoked", "user_id", "revoked_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False, default="web")
    mfa_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # step-up 2FA 信任原点（epoch）：随刷新轮换继承，保留 1 小时信任窗口不被 15min access 轮换重置
    mfa_at: Mapped[datetime.datetime | None] = mapped_column(UTCDateTime, nullable=True)
    active_roles: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    # 第三方 OAuth 会话：绑定的客户端与 scope。首方会话两者为 NULL。
    client_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    scopes: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    # step-up 提权截止时刻（sudo 完成时写入；刷新轮换不继承）。
    sudo_until: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    # ── 桌面「设备与会话」页的真实来源 ───────────────────────────────
    # 客户端设备标识（X-Device-Id，桌面为 udid 的 sha256）：同一设备刷新轮换后不变，
    # /stargate/devices 据此把多条会话聚合为一台设备。
    device_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # 设备名/型号来自 User-Agent 解析；label 是用户自定义重命名（PATCH label 落在这里）。
    device_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # 与桌面 SnAuthDevice.platform 同一编码：1=Web 2=iOS 3=Android 4=macOS 5=Windows
    # 6=Linux；0=未知。
    platform: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # GeoIP 位置（仅当反代提供可信地理头时写入；无数据就是 NULL，不编造）。
    location: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # 2FA 选择「信任此设备」时置真；租户会话页据此显示可信标记。
    trusted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 第三方授权（OAuth）会话从发起授权的登录会话派生：树视图的 children。
    parent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    # 最后一次刷新/使用时刻；在线判断与 last_granted_at 都基于它（无则回落到 created_at）。
    last_used_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    expires_at: Mapped[datetime.datetime] = mapped_column(UTCDateTime, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    revoked_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )

    user: Mapped[User] = relationship(back_populates="refresh_tokens")


class RevokedAccessToken(AuthBase):
    """已撤销的 access token（按 ``jti``）——**关闭 Redis 持久化后的撤销权威面**。

    背景：``jti:block:{jti}``（``core.redis``）只是**快速预检**，Redis 重启即空。对前台
    会话这不是问题（登出会 bump ``token_version``，DB 里有兜底判据）；但 **admin 单设备登出
    刻意不 bump token_version**（那会连带踢掉该管理员的其他设备），jti 是它**唯一**的撤销依据
    ——Redis 一旦无持久化，重启后已登出的 admin token 会在剩余 15min 内复活。

    故这里落一张持久表：写入与 Redis 预检同时进行，读取在 Redis 未命中时兜底。是
    ``token_revocation`` 模块 docstring 所声明「撤销状态权威在 DB」的落地。

    主键取 ``jti`` 本身（查询即按 jti 命中，无需额外唯一索引）；``expires_at`` 建索引供
    过期清理扫描（TTL 语义从 Redis 的 ``ex`` 移交到这里）。
    """

    __tablename__: str = "revoked_access_tokens"
    __table_args__: tuple[Any, ...] = (
        Index("ix_revoked_access_tokens_expires", "expires_at"),
    )

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    # 原 token 的 exp：到期后本行无意义，由清理任务按此列删除
    expires_at: Mapped[datetime.datetime] = mapped_column(UTCDateTime, nullable=False)
    revoked_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class EmailVerification(UUIDPrimaryKeyMixin, AuthBase):
    __tablename__: str = "email_verifications"
    __table_args__: tuple[Any, ...] = (
        Index(
            "ix_email_verifications_lookup", "email", "purpose", "used", "created_at"
        ),
    )

    email: Mapped[str] = mapped_column(String(200), nullable=False)
    code_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    purpose: Mapped[str] = mapped_column(String(50), nullable=False)
    nonce: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    expires_at: Mapped[datetime.datetime] = mapped_column(UTCDateTime, nullable=False)
    used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class PhoneVerification(UUIDPrimaryKeyMixin, AuthBase):
    __tablename__: str = "phone_verifications"
    __table_args__: tuple[Any, ...] = (
        Index(
            "ix_phone_verifications_lookup", "phone", "purpose", "used", "created_at"
        ),
    )

    phone: Mapped[str] = mapped_column(String(20), nullable=False)
    code_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    purpose: Mapped[str] = mapped_column(String(50), nullable=False)
    nonce: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    expires_at: Mapped[datetime.datetime] = mapped_column(UTCDateTime, nullable=False)
    used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class MagicLink(UUIDPrimaryKeyMixin, AuthBase):
    __tablename__: str = "magic_links"
    __table_args__: tuple[Any, ...] = (
        Index("ix_magic_links_hash_purpose", "token_hash", "purpose"),
    )

    email: Mapped[str] = mapped_column(String(200), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    purpose: Mapped[str] = mapped_column(String(50), nullable=False)
    expires_at: Mapped[datetime.datetime] = mapped_column(UTCDateTime, nullable=False)
    used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class UserOAuth(UUIDPrimaryKeyMixin, AuthBase):
    __tablename__: str = "user_oauths"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("provider", "provider_user_id", name="uq_oauth_provider_user"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    provider_user_id: Mapped[str] = mapped_column(String(200), nullable=False)
    provider_email: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )

    user: Mapped[User] = relationship(back_populates="oauth_bindings")


class TOTP(AuthBase):
    __tablename__: str = "totp"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    secret: Mapped[str] = mapped_column(String(128), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    confirmed_saved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_counter: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )

    user: Mapped[User] = relationship(back_populates="totp")


class RecoveryCode(UUIDPrimaryKeyMixin, AuthBase):
    __tablename__: str = "recovery_codes"
    __table_args__: tuple[Any, ...] = (
        Index("ix_recovery_codes_user_hash", "user_id", "code_hash"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    code_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )

    user: Mapped[User] = relationship(back_populates="recovery_codes")


class TempTokenUsage(UUIDPrimaryKeyMixin, AuthBase):
    """跟踪用于 2FA 验证的一次性临时令牌。"""

    __tablename__: str = "temp_token_usages"

    token_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    purpose: Mapped[str] = mapped_column(String(20), nullable=False, default="2fa")
    txn_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    consumed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class SetupTransaction(UUIDPrimaryKeyMixin, AuthBase):
    """绑定到设置临时令牌的一次性 TOTP 设置事务。"""

    __tablename__: str = "setup_transactions"

    token_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    consumed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    expires_at: Mapped[datetime.datetime] = mapped_column(UTCDateTime, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class AuthChallenge(UUIDPrimaryKeyMixin, AuthBase):
    """挑战-因子轮转的一次登录尝试。

    服务端持有「谁在登录 / 走到第几步 / 还剩哪些因子」，客户端只按 ``steps_left``
    渲染因子并逐个提交。与 stargate 的差异（不绑 IP、因子渐进披露）见
    :mod:`auth.challenge` 模块注释。
    """

    __tablename__: str = "auth_challenges"
    __table_args__: tuple[Any, ...] = (
        Index("ix_auth_challenges_device_status", "device_hash", "status"),
    )

    # 用户输入的账号（用户名/邮箱/手机号）；建挑战时不查库，避免账号枚举。
    account: Mapped[str] = mapped_column(String(200), nullable=False)
    purpose: Mapped[str] = mapped_column(String(20), nullable=False, default="login")
    # step-up 挑战绑定的会话（refresh token 哈希）：提权只作用于发起它的那台设备。
    session_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 绑定客户端设备而非 IP：桌面端换网络时绑 IP 会把合法挑战判成 404。
    device_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    # 已完成 / 待完成的因子；``steps_left[0]`` 就是下一步必须提交的因子。
    steps_done: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    steps_left: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    consumed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    expires_at: Mapped[datetime.datetime] = mapped_column(UTCDateTime, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class PendingRegistration(UUIDPrimaryKeyMixin, AuthBase):
    """存储待处理的普通注册数据，直到联系方式被验证。"""

    __tablename__: str = "pending_registrations"

    txn_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    username: Mapped[str] = mapped_column(String(100), nullable=False)
    hashed_password: Mapped[str] = mapped_column(Text, nullable=False)
    email: Mapped[str | None] = mapped_column(String(200), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # apply 模式注册理由：在「发起注册」时收集、存到 pending，验证完成后写进 users.apply_reason
    apply_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    consumed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    expires_at: Mapped[datetime.datetime] = mapped_column(UTCDateTime, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class RecoveryTransaction(UUIDPrimaryKeyMixin, AuthBase):
    """专用的管理员密码恢复事务，支持双重验证。"""

    __tablename__: str = "recovery_transactions"

    txn_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    contact: Mapped[str] = mapped_column(String(200), nullable=False)
    contact_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    totp_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    consumed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    state: Mapped[str] = mapped_column(
        String(40), nullable=False, default="contact_pending"
    )
    failed_contact_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    failed_second_factor_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    failed_setup_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    recovery_jti_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    completed_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    expires_at: Mapped[datetime.datetime] = mapped_column(UTCDateTime, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class PasskeyCredential(UUIDPrimaryKeyMixin, AuthBase):
    __tablename__: str = "passkey_credentials"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    credential_id: Mapped[str] = mapped_column(String(256), unique=True, nullable=False)
    public_key: Mapped[str] = mapped_column(Text, nullable=False)
    sign_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    device_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )

    user: Mapped[User] = relationship(back_populates="passkey_credentials")


class AuditLog(UUIDPrimaryKeyMixin, AuthBase):
    """审计流水按 ``created_at`` 分区；时间列必须参与 hypertable 主键。"""

    __tablename__: str = "audit_logs"

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(200), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, primary_key=True
    )


class PasskeyChallenge(UUIDPrimaryKeyMixin, AuthBase):
    """WebAuthn 挑战码，跨 worker 共享，过期自动失效。"""

    __tablename__: str = "passkey_challenges"

    challenge_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    challenge: Mapped[str] = mapped_column(Text, nullable=False)
    consumed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    expires_at: Mapped[datetime.datetime] = mapped_column(UTCDateTime, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class OAuthState(UUIDPrimaryKeyMixin, AuthBase):
    """临时的 OAuth 状态令牌，用于 CSRF 保护。"""

    __tablename__: str = "oauth_states"

    state: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    purpose: Mapped[str] = mapped_column(
        String(20), nullable=False
    )  # "login" or "bind"
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )  # 仅 bind 场景：发起绑定的用户
    # 桌面端（loopback）登录：回调不再把令牌吐给浏览器，而是重定向到
    # desktop_redirect 并带一次性 code；desktop_challenge 是客户端 PKCE
    # 承诺（verifier 的 SHA-256 hex），兑换时必须出示 verifier。
    desktop_redirect: Mapped[str | None] = mapped_column(
        String(2048), nullable=True
    )
    desktop_challenge: Mapped[str | None] = mapped_column(
        String(128), nullable=True
    )
    consumed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    expires_at: Mapped[datetime.datetime] = mapped_column(UTCDateTime, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class OAuthDesktopCode(UUIDPrimaryKeyMixin, AuthBase):
    """桌面 OAuth 的一次性兑换码（2 分钟 TTL，单次有效）。

    ``result`` 直接保存回调原本要返回给浏览器的 AuthTokenData（含令牌或
    requires_2fa/temp_token/admission_status），兑换时原样返回，避免兑换时
    重走登录门禁而与回调结果不一致。
    """

    __tablename__: str = "oauth_desktop_codes"

    code: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    challenge: Mapped[str] = mapped_column(String(128), nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    consumed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    expires_at: Mapped[datetime.datetime] = mapped_column(UTCDateTime, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class OnboardingProgress(AuthBase):
    """注册后四步引导向导的分步持久化进度（每用户一行）。

    ``data`` 为以步骤号为 key 的分步合并数据，如 ``{1: {...}, 2: {...}}``。
    与前端 ``useOnboardingFlow`` 的 ``OnboardingState`` 契约对齐。
    """

    __tablename__: str = "onboarding_progress"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    step: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    completed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )


class User(UUIDPrimaryKeyMixin, AuthBase):
    __tablename__: str = "users"

    username: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    email: Mapped[str | None] = mapped_column(String(200), unique=True, nullable=True)
    hashed_password: Mapped[str] = mapped_column(Text, nullable=False)
    phone: Mapped[str | None] = mapped_column(String(20), unique=True, nullable=True)
    account_level: Mapped[str] = mapped_column(
        String(10), nullable=False, default="local"
    )
    is_locked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    locked_until: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    failed_login_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 准入状态：active=可登录；pending=待管理员审批；rejected=已拒绝。
    # 与 is_locked 分离：is_locked 是失败次数/封禁语义，admission_status 只表达「准不准进」。
    admission_status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="active",
        server_default="active",
        index=True,
    )
    apply_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    applied_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    admission_reviewed_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    admission_reviewed_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    reject_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_rejected_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    # 账号激活时刻：邀请码消费（或其它显式激活路径）写入；它是对外 activated_at 的
    # 权威来源，与「已绑定联系方式」共同构成激活判据。
    activated_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso, onupdate=now_iso
    )

    profile: Mapped[Profile] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    # 子表 FK 均带 ondelete="CASCADE"：这里补 ORM 侧 cascade + passive_deletes，
    # 使 session.delete(user) 不再逐个把子行 user_id 置 NULL（那些列 NOT NULL，会抛
    # IntegrityError），而是交给 DB 级联删除
    refresh_tokens: Mapped[list[RefreshToken]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    oauth_bindings: Mapped[list[UserOAuth]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    totp: Mapped[TOTP | None] = relationship(
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    recovery_codes: Mapped[list[RecoveryCode]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    passkey_credentials: Mapped[list[PasskeyCredential]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )


class Profile(AuthBase):
    __tablename__: str = "profiles"

    # 与本模块其余 FK 一致补 ondelete：裸 FK 是 NO ACTION，DB 级 DELETE users 会因
    # 外键冲突失败（ORM 侧靠 profile 关系的 delete-orphan 兜底，但 DB 语义应自洽）
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    nickname: Mapped[str | None] = mapped_column(String(100), nullable=True)
    avatar: Mapped[str | None] = mapped_column(Text, nullable=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="member")
    bio: Mapped[str | None] = mapped_column(Text, nullable=True)
    contact_links: Mapped[list[dict[str, str | None]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    # 当前展示的徽章（SnAccountBadge 形状）。徽章本身按等级里程碑计算，这里只存
    # 用户选中的那一枚；/stargate/accounts/*/badges/active 写入。
    active_badge: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    user: Mapped[User] = relationship(back_populates="profile")


class UserRole(AuthBase):
    """附加用户角色（UA）；基础角色由 users.account_level + profiles.role 派生。"""

    __tablename__ = "user_roles"
    __table_args__ = (Index("ix_user_roles_role_name_user_id", "role_name", "user_id"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role_name: Mapped[str] = mapped_column(String(40), primary_key=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class TinodeLink(AuthBase):
    """LKM 用户 ↔ Tinode 账号映射（聊天身份桥，见 docs/superpowers/specs 聊天设计）。

    Tinode 是独立聊天服务，账号由它按 ``usr<base64url(64bit)>`` 分配。首登时 LKM 的
    REST 认证桥返回 ``newacc`` 让 Tinode 建号，Tinode 再回调 ``link`` 把分配到的 uid
    报回来，落在这张表；此后登录直接返回该 uid，不再建号。账号真身始终在 Tinode 库，
    这里只存单向映射；删除用户行不级联删 Tinode 账号（治理侧另走 Tinode root API）。
    """

    __tablename__ = "tinode_links"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    tinode_uid: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class ChatBan(AuthBase):
    """聊天封禁：Tinode 认证桥在换发聊天身份前检查它。

    独立成表而非给 ``users`` 加列——生产默认的 ``create_all`` 只建缺失表、不改既有表，
    新表可以随版本平滑上线。``banned_until is None`` 表示永久封禁。正在连着的 Tinode
    会话要等其 token 过期才断开（见 ``auth/chat_identity.py`` 模块注释）。
    """

    __tablename__ = "chat_bans"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    banned_until: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    reason: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )


class AuthQrSession(UUIDPrimaryKeyMixin, AuthBase):
    """扫码/设备码登录会话（Solar QR 登录兼容面）。

    新设备创建会话并轮询；已登录设备扫码后批准，批准时把签发的令牌暂存于此，
    新设备下次轮询一次性取走（``consumed_at`` 置位后清空令牌）。
    """

    __tablename__ = "auth_qr_sessions"
    __table_args__ = (
        UniqueConstraint("user_code", name="uq_auth_qr_sessions_code"),
        Index("ix_auth_qr_sessions_device", "device_hash", "status"),
    )

    device_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    device_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default=""
    )
    platform: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending"
    )
    user_code: Mapped[str] = mapped_column(String(16), nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    token_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True
    )
    expires_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False
    )
    approved_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    consumed_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=now_iso
    )
