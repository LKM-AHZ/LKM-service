"""账户增强域 ORM：看板、状态、社会信用、操作日志、处罚、从属咒语、联系人、连接、NFC 护照。

桌面端把这些页面的 wire 形状冻结在 ``solar_network_sdk`` 的 ``Sn*`` 模型里，本模块只
负责按同一形状读写；不建跨域 FK（``account_id`` 一律裸 uuid，auth 域权威）。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import (
    Base,
    SoftDeleteMixin,
    UTCDateTime,
    UUIDPrimaryKeyMixin,
    now_iso,
)


def _created() -> datetime.datetime:
    return now_iso()


class AccountBoard(Base):
    """账号主页看板：整块 JSON 数组（元素形状由桌面编辑器定义）。"""

    __tablename__: str = "account_boards"

    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    items: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class AccountStatus(UUIDPrimaryKeyMixin, Base):
    """账号当前状态（心情/忙碌/勿扰），每人至多一条。"""

    __tablename__: str = "account_statuses"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("user_id", name="uq_account_statuses_user"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    attitude: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    type: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    label: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    symbol: Mapped[str | None] = mapped_column(String(64), nullable=True)
    icon_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    background_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    cleared_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class AccountSecurityPreference(Base):
    """账户安全模式偏好（``default`` / ``lockdown`` / ``lockoff``），每人至多一条。"""

    __tablename__: str = "account_security_preferences"

    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    mode: Mapped[str] = mapped_column(String(32), nullable=False, default="default")
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class AccountSocialCreditRecord(UUIDPrimaryKeyMixin, Base):
    """社会信用变动流水；余额 = 基线 100 + 全部 delta。"""

    __tablename__: str = "account_social_credit_records"
    __table_args__: tuple[Any, ...] = (
        Index("ix_social_credit_records_account", "account_id"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    delta: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    reason_type: Mapped[str] = mapped_column(
        String(64), nullable=False, default="manual"
    )
    reason: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    expired_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )
    deleted_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )


class AccountActionLog(UUIDPrimaryKeyMixin, Base):
    """账号操作日志（本域写面记录；auth 审计流水不跨库读）。"""

    __tablename__: str = "account_action_logs"
    __table_args__: tuple[Any, ...] = (
        Index("ix_account_action_logs_account", "account_id", "created_at"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    action: Mapped[str] = mapped_column(String(200), nullable=False)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    user_agent: Mapped[str | None] = mapped_column(String(500), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )
    deleted_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )


class AccountPunishment(UUIDPrimaryKeyMixin, SoftDeleteMixin, Base):
    """账号处罚（后台创建）。"""

    __tablename__: str = "account_punishments"
    __table_args__: tuple[Any, ...] = (
        Index("ix_account_punishments_account", "account_id", "created_at"),
        Index("ix_account_punishments_creator", "creator_id"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    creator_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    type: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    expired_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    blocked_permissions: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    social_credit_reduction: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class AccountAffiliationSpell(UUIDPrimaryKeyMixin, SoftDeleteMixin, Base):
    """注册邀请 / 转化追踪咒语。"""

    __tablename__: str = "account_affiliation_spells"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("spell", name="uq_affiliation_spells_spell"),
        Index("ix_affiliation_spells_account", "account_id"),
    )

    spell: Mapped[str] = mapped_column(String(64), nullable=False)
    #: 0 = RegistrationInvite（当前唯一类型）
    type: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    account_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    expires_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    affected_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class AccountAffiliationResult(UUIDPrimaryKeyMixin, SoftDeleteMixin, Base):
    """一次咒语转化结果。"""

    __tablename__: str = "account_affiliation_results"
    __table_args__: tuple[Any, ...] = (
        Index("ix_affiliation_results_spell", "spell_id"),
    )

    resource_identifier: Mapped[str] = mapped_column(String(200), nullable=False)
    spell_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("account_affiliation_spells.id"), nullable=False
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class AccountContact(UUIDPrimaryKeyMixin, SoftDeleteMixin, Base):
    """附加联系方式；邮箱/电话的权威绑定仍在 auth，本表只存桌面端追加的条目。"""

    __tablename__: str = "account_contacts"
    __table_args__: tuple[Any, ...] = (
        Index("ix_account_contacts_account", "account_id"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    type: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content: Mapped[str] = mapped_column(String(300), nullable=False)
    verified_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_public: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class AccountConnection(UUIDPrimaryKeyMixin, SoftDeleteMixin, Base):
    """第三方连接（桌面端只读/删除/可见性；连接授权流程仍由 auth OAuth 承担）。"""

    __tablename__: str = "account_connections"
    __table_args__: tuple[Any, ...] = (
        Index("ix_account_connections_account", "account_id"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    provided_identifier: Mapped[str] = mapped_column(String(200), nullable=False)
    is_public: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    last_used_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class AccountNfcTag(UUIDPrimaryKeyMixin, SoftDeleteMixin, Base):
    """NFC 实体护照（桌面端扫描/注册/认领）。"""

    __tablename__: str = "account_nfc_tags"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("uid", name="uq_account_nfc_tags_uid"),
        Index("ix_account_nfc_tags_owner", "owner_id"),
    )

    uid: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str | None] = mapped_column(String(100), nullable=True)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_locked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_encrypted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_seen_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class DevelopApp(UUIDPrimaryKeyMixin, Base):
    """看板小组件来源应用（``/develop/apps/board``）。

    桌面只读：按 slug 列出应用及其可放置到账号看板的 widget 定义（JSON 数组，
    元素形状由应用开发者声明）。
    """

    __tablename__: str = "develop_apps"
    __table_args__: tuple[Any, ...] = (
        UniqueConstraint("slug", name="uq_develop_apps_slug"),
    )

    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    picture_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    board_widgets: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, default=_created, onupdate=_created
    )


class LandingAsset(UUIDPrimaryKeyMixin, Base):
    """运营配置的启动素材，配置内容只经 LandingAssetIn 验证写入。"""

    __tablename__ = "landing_assets"
    data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class AccountPresence(Base):
    """每个已认证设备的短期心跳；过期后不再计入在线/空闲状态。"""

    __tablename__ = "account_presence"
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    device_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    last_active_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False
    )
    expires_at: Mapped[datetime.datetime] = mapped_column(
        UTCDateTime, nullable=False, index=True
    )


class AccountStatusHistory(UUIDPrimaryKeyMixin, Base):
    """状态变更历史；开始与结束时间用于月历归档。"""

    __tablename__ = "account_status_history"
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    started_at: Mapped[datetime.datetime] = mapped_column(UTCDateTime, nullable=False)
    ended_at: Mapped[datetime.datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
