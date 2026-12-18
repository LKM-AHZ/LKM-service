"""账户增强域读写：看板/状态/社会信用/操作日志/处罚/从属/联系人/连接/NFC/徽章。

所有出参是 ``solar_network_sdk`` 的 ``Sn*`` wire 形状（裸 JSON）。分页函数返回
``(rows, total)``，由路由把总数写进 ``X-Total``。
"""

from __future__ import annotations

import datetime
import secrets
import string
import uuid
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.contracts import CurrentUser, UserSnapshot
from app.db.base import now_iso
from app.err import BizError, CommonErr
from app.modules.accounts.models import (
    AccountActionLog,
    AccountAffiliationResult,
    AccountAffiliationSpell,
    AccountBoard,
    AccountConnection,
    AccountContact,
    AccountNfcTag,
    AccountPunishment,
    AccountSecurityPreference,
    AccountSocialCreditRecord,
    AccountStatus,
    AccountStatusHistory,
)
from app.modules.accounts.schemas import (
    AffiliationCreateIn,
    ContactIn,
    NfcAdminRegisterIn,
    NfcTagIn,
    NfcTagUpdate,
    PunishmentCreateIn,
    PunishmentUpdateIn,
    StatusIn,
)
from app.ports import interaction as interaction_port
from app.ports import points as points_port
from app.ports.snapshot import get_user_snapshot, get_user_snapshot_by_username

CREDIT_BASELINE = settings.credit_baseline

_SPELL_ALPHABET = string.ascii_lowercase + string.digits


def _id(value: Any) -> str | None:
    return str(value) if value is not None else None


# ---------------------------------------------------------------- 看板


async def get_board(db: AsyncSession, user_id: uuid.UUID) -> list[dict[str, Any]]:
    row = await db.get(AccountBoard, user_id)
    return list(row.items or []) if row is not None else []


async def put_board(
    db: AsyncSession, user_id: uuid.UUID, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    row = await db.get(AccountBoard, user_id)
    if row is None:
        row = AccountBoard(user_id=user_id, items=items)
        db.add(row)
    else:
        row.items = items
    await db.flush()
    return list(items)


# ---------------------------------------------------------------- 状态


def _status_wire(row: AccountStatus) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "attitude": row.attitude,
        "is_online": False,
        "is_idle": False,
        "idle_since": None,
        "is_customized": True,
        "type": row.type,
        "label": row.label,
        "symbol": row.symbol,
        "icon": {"id": str(row.icon_id), "mime_type": "image/*"}
        if row.icon_id
        else None,
        "background": {"id": str(row.background_id), "mime_type": "image/*"}
        if row.background_id
        else None,
        "meta": row.meta,
        "cleared_at": row.cleared_at,
        "app_identifier": None,
        "is_automated": False,
        "account_id": str(row.user_id),
        "account": None,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "deleted_at": None,
        "online_devices": [],
    }


async def _status_row(
    db: AsyncSession, user_id: uuid.UUID
) -> AccountStatus | None:
    result = await db.execute(
        select(AccountStatus).where(AccountStatus.user_id == user_id).execution_options(populate_existing=True)
    )
    return result.scalars().first()


async def get_status(db: AsyncSession, user_id: uuid.UUID) -> dict[str, Any] | None:
    row = await _status_row(db, user_id)
    if row is None:
        return None
    if row.cleared_at is not None and row.cleared_at <= now_iso():
        return None
    from app.modules.accounts.presence import status_wire

    return await status_wire(db, row)


async def set_status(
    db: AsyncSession,
    user_id: uuid.UUID,
    payload: StatusIn,
    *,
    partial: bool,
) -> dict[str, Any]:
    from app.modules.accounts.presence import archive_status, status_wire

    await db.execute(select(func.pg_catalog.pg_advisory_xact_lock(
        func.pg_catalog.hashtextextended(f"account-status:{user_id}", 0))))
    row = await _status_row(db, user_id)
    await archive_status(db, user_id)
    data = payload.model_dump(exclude_unset=True)
    if row is None:
        row = AccountStatus(user_id=user_id)
        db.add(row)
        partial = False
    if not partial:
        row.attitude = payload.attitude
        row.type = payload.type
        row.label = payload.label
        row.symbol = payload.symbol
        row.icon_id = payload.icon_id
        row.background_id = payload.background_id
        row.cleared_at = payload.cleared_at
    else:
        for field, value in data.items():
            setattr(row, field, value)
    if row.cleared_at is not None and row.cleared_at <= now_iso():
        # 立即过期的状态等同未设置，别让它再被读到。
        row.cleared_at = now_iso() - datetime.timedelta(seconds=1)
    await db.flush()
    from fastapi.encoders import jsonable_encoder

    db.add(
        AccountStatusHistory(
            user_id=user_id,
            data=jsonable_encoder(_status_wire(row)),
            started_at=now_iso(),
            ended_at=row.cleared_at,
        )
    )
    await db.flush()
    return await status_wire(db, row)


async def clear_status(db: AsyncSession, user_id: uuid.UUID) -> None:
    from app.modules.accounts.presence import archive_status

    await db.execute(select(func.pg_catalog.pg_advisory_xact_lock(
        func.pg_catalog.hashtextextended(f"account-status:{user_id}", 0))))
    await archive_status(db, user_id)
    row = await _status_row(db, user_id)
    if row is not None:
        await db.delete(row)
        await db.flush()


# ---------------------------------------------------------------- 社会信用


def credit_level(balance: float) -> int:
    """与桌面 ``credits.dart`` 的分档一致：<100 差(-1) / <150 正常(0) /
    <200 良好(1) / 其余优秀(2)。"""
    if balance < 100:
        return -1
    if balance < 150:
        return 0
    if balance < 200:
        return 1
    return 2


async def credit_balance(db: AsyncSession, user_id: uuid.UUID) -> float:
    total = await db.scalar(
        select(func.coalesce(func.sum(AccountSocialCreditRecord.delta), 0.0))
        .where(AccountSocialCreditRecord.account_id == user_id)
        .where(AccountSocialCreditRecord.deleted_at.is_(None))
        .where(
            or_(
                AccountSocialCreditRecord.expired_at.is_(None),
                AccountSocialCreditRecord.expired_at > now_iso(),
            )
        )
    )
    return CREDIT_BASELINE + float(total or 0.0)


def _credit_wire(row: AccountSocialCreditRecord) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "delta": row.delta,
        "reason_type": row.reason_type,
        "reason": row.reason,
        "expired_at": row.expired_at,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "deleted_at": row.deleted_at,
    }


async def credit_history(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    offset: int,
    take: int,
) -> tuple[list[dict[str, Any]], int]:
    where = (
        AccountSocialCreditRecord.account_id == user_id,
        AccountSocialCreditRecord.deleted_at.is_(None),
    )
    total = await db.scalar(
        select(func.count()).select_from(AccountSocialCreditRecord).where(*where)
    )
    result = await db.execute(
        select(AccountSocialCreditRecord)
        .where(*where)
        .order_by(AccountSocialCreditRecord.created_at.desc())
        .offset(offset)
        .limit(take)
    )
    return [_credit_wire(row) for row in result.scalars().all()], int(total or 0)


async def add_credit_record(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    delta: float,
    reason_type: str,
    reason: str,
) -> None:
    db.add(
        AccountSocialCreditRecord(
            account_id=user_id,
            delta=delta,
            reason_type=reason_type,
            reason=reason,
        )
    )
    await db.flush()


# ---------------------------------------------------------------- 操作日志


async def log_action(
    db: AsyncSession,
    user_id: uuid.UUID,
    action: str,
    *,
    request_meta: dict[str, str | None] | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    request_meta = request_meta or {}
    db.add(
        AccountActionLog(
            account_id=user_id,
            action=action,
            meta=meta or {},
            user_agent=request_meta.get("user_agent") or None,
            ip_address=request_meta.get("ip_address") or None,
        )
    )
    await db.flush()


def _action_wire(row: AccountActionLog) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "action": row.action,
        "meta": row.meta or {},
        "user_agent": row.user_agent,
        "ip_address": row.ip_address,
        "location": None,
        "account_id": str(row.account_id),
        "session_id": None,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "deleted_at": row.deleted_at,
    }


async def list_actions(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    action: str | None,
    offset: int,
    take: int,
) -> tuple[list[dict[str, Any]], int]:
    where = [AccountActionLog.account_id == user_id]
    if action:
        where.append(AccountActionLog.action == action)
    total = await db.scalar(
        select(func.count()).select_from(AccountActionLog).where(*where)
    )
    result = await db.execute(
        select(AccountActionLog)
        .where(*where)
        .order_by(AccountActionLog.created_at.desc())
        .offset(offset)
        .limit(take)
    )
    return [_action_wire(row) for row in result.scalars().all()], int(total or 0)


# ---------------------------------------------------------------- 处罚


def _punishment_wire(row: AccountPunishment) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "reason": row.reason,
        "expired_at": row.expired_at,
        "type": row.type,
        "blocked_permissions": row.blocked_permissions,
        "account_id": str(row.account_id),
        "account": None,
        "creator_id": _id(row.creator_id),
        "creator": None,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "deleted_at": row.deleted_at,
    }


async def _user_id_for_username(db: AsyncSession, username: str) -> uuid.UUID:
    snapshot = await get_user_snapshot_by_username(db, username=username)
    if snapshot is None:
        raise BizError(CommonErr.NOT_FOUND, "account not found")
    return snapshot.user_id


async def list_punishments(
    db: AsyncSession,
    username: str,
    *,
    offset: int,
    take: int,
) -> tuple[list[dict[str, Any]], int]:
    account_id = await _user_id_for_username(db, username)
    where = [
        AccountPunishment.account_id == account_id,
        AccountPunishment.deleted_at.is_(None),
    ]
    total = await db.scalar(
        select(func.count()).select_from(AccountPunishment).where(*where)
    )
    result = await db.execute(
        select(AccountPunishment)
        .where(*where)
        .order_by(AccountPunishment.created_at.desc())
        .offset(offset)
        .limit(take)
    )
    return [_punishment_wire(row) for row in result.scalars().all()], int(
        total or 0
    )


async def punishment_overview(
    db: AsyncSession, username: str
) -> dict[str, Any] | None:
    account_id = await _user_id_for_username(db, username)
    now = now_iso()
    result = await db.execute(
        select(AccountPunishment)
        .where(
            AccountPunishment.account_id == account_id,
            AccountPunishment.deleted_at.is_(None),
        )
        .where(
            (AccountPunishment.expired_at.is_(None))
            | (AccountPunishment.expired_at > now)
        )
        .order_by(AccountPunishment.type.desc(), AccountPunishment.created_at.desc())
        .limit(1)
    )
    row = result.scalars().first()
    return _punishment_wire(row) if row is not None else None


async def create_punishment(
    db: AsyncSession,
    username: str,
    creator: CurrentUser,
    payload: PunishmentCreateIn,
) -> dict[str, Any]:
    account_id = await _user_id_for_username(db, username)
    row = AccountPunishment(
        account_id=account_id,
        creator_id=creator.id,
        reason=payload.reason,
        type=payload.type,
        expired_at=payload.expired_at,
        blocked_permissions=payload.blocked_permissions,
        social_credit_reduction=payload.social_credit_reduction,
    )
    db.add(row)
    await db.flush()
    if payload.social_credit_reduction:
        await add_credit_record(
            db,
            account_id,
            delta=-float(payload.social_credit_reduction),
            reason_type="punishment",
            reason=payload.reason or "punishment",
        )
    await log_action(
        db, creator.id, "punishment.create", meta={"target": str(account_id)}
    )
    return _punishment_wire(row)


async def update_punishment(
    db: AsyncSession,
    username: str,
    punishment_id: uuid.UUID,
    payload: PunishmentUpdateIn,
) -> dict[str, Any]:
    account_id = await _user_id_for_username(db, username)
    row = await db.get(AccountPunishment, punishment_id)
    if (
        row is None
        or row.account_id != account_id
        or row.deleted_at is not None
    ):
        raise BizError(CommonErr.NOT_FOUND, "punishment not found")
    data = payload.model_dump(exclude_unset=True)
    for field, value in data.items():
        if field == "expired_at" and value is None:
            row.expired_at = None
        else:
            setattr(row, field, value)
    await db.flush()
    return _punishment_wire(row)


async def delete_punishment(
    db: AsyncSession,
    username: str,
    punishment_id: uuid.UUID,
    actor: CurrentUser,
) -> None:
    account_id = await _user_id_for_username(db, username)
    row = await db.get(AccountPunishment, punishment_id)
    if (
        row is None
        or row.account_id != account_id
        or row.deleted_at is not None
    ):
        raise BizError(CommonErr.NOT_FOUND, "punishment not found")
    row.deleted_at = now_iso()
    await db.flush()
    await log_action(
        db, actor.id, "punishment.delete", meta={"punishment": str(row.id)}
    )


async def created_punishments(
    db: AsyncSession,
    creator_id: uuid.UUID,
    *,
    offset: int,
    take: int,
) -> tuple[list[dict[str, Any]], int]:
    where = [
        AccountPunishment.creator_id == creator_id,
        AccountPunishment.deleted_at.is_(None),
    ]
    total = await db.scalar(
        select(func.count()).select_from(AccountPunishment).where(*where)
    )
    result = await db.execute(
        select(AccountPunishment)
        .where(*where)
        .order_by(AccountPunishment.created_at.desc())
        .offset(offset)
        .limit(take)
    )
    return [_punishment_wire(row) for row in result.scalars().all()], int(
        total or 0
    )


# ---------------------------------------------------------------- 从属咒语


def _affiliation_wire(row: AccountAffiliationSpell) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "spell": row.spell,
        "type": row.type,
        "expires_at": row.expires_at,
        "affected_at": row.affected_at,
        "meta": row.meta or {},
        "account_id": _id(row.account_id),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "deleted_at": row.deleted_at,
    }


def _affiliation_result_wire(row: AccountAffiliationResult) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "resource_identifier": row.resource_identifier,
        "spell_id": str(row.spell_id),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "deleted_at": row.deleted_at,
    }


async def create_affiliation(
    db: AsyncSession, account_id: uuid.UUID, payload: AffiliationCreateIn
) -> dict[str, Any]:
    spell = payload.spell or "".join(
        secrets.choice(_SPELL_ALPHABET) for _ in range(8)
    )
    exists = await db.scalar(
        select(AccountAffiliationSpell.id).where(
            AccountAffiliationSpell.spell == spell
        )
    )
    if exists is not None:
        raise BizError(CommonErr.CONFLICT, "spell already exists")
    row = AccountAffiliationSpell(
        spell=spell,
        type=0,
        account_id=account_id,
        meta={
            "max_usages": payload.max_usages,
            "skip_tests": payload.skip_tests,
        },
    )
    db.add(row)
    await db.flush()
    return _affiliation_wire(row)


async def list_affiliations(
    db: AsyncSession,
    account_id: uuid.UUID,
    *,
    order: str,
    desc: bool,
    offset: int,
    take: int,
) -> tuple[list[dict[str, Any]], int]:
    where = [
        AccountAffiliationSpell.account_id == account_id,
        AccountAffiliationSpell.deleted_at.is_(None),
    ]
    total = await db.scalar(
        select(func.count()).select_from(AccountAffiliationSpell).where(*where)
    )
    if order == "usage":
        usage = func.count(AccountAffiliationResult.id)
        stmt = (
            select(AccountAffiliationSpell)
            .outerjoin(
                AccountAffiliationResult,
                AccountAffiliationResult.spell_id
                == AccountAffiliationSpell.id,
            )
            .where(*where)
            .group_by(AccountAffiliationSpell.id)
            .order_by(usage.desc() if desc else usage.asc())
        )
    else:
        column = AccountAffiliationSpell.created_at
        stmt = select(AccountAffiliationSpell).where(*where).order_by(
            column.desc() if desc else column.asc()
        )
    result = await db.execute(stmt.offset(offset).limit(take))
    rows = result.scalars().all()
    return [_affiliation_wire(row) for row in rows], int(total or 0)


async def get_affiliation(
    db: AsyncSession, spell_id: uuid.UUID
) -> dict[str, Any]:
    row = await db.get(AccountAffiliationSpell, spell_id)
    if row is None or row.deleted_at is not None:
        raise BizError(CommonErr.NOT_FOUND, "affiliation not found")
    return _affiliation_wire(row)


async def delete_affiliation(
    db: AsyncSession, spell_id: uuid.UUID, actor: CurrentUser
) -> None:
    row = await db.get(AccountAffiliationSpell, spell_id)
    if row is None or row.deleted_at is not None:
        raise BizError(CommonErr.NOT_FOUND, "affiliation not found")
    row.deleted_at = now_iso()
    await db.flush()
    await log_action(
        db, actor.id, "affiliation.delete", meta={"spell": str(spell_id)}
    )


async def list_affiliation_results(
    db: AsyncSession,
    spell_id: uuid.UUID,
    *,
    desc: bool,
    offset: int,
    take: int,
) -> tuple[list[dict[str, Any]], int]:
    where = [
        AccountAffiliationResult.spell_id == spell_id,
        AccountAffiliationResult.deleted_at.is_(None),
    ]
    total = await db.scalar(
        select(func.count()).select_from(AccountAffiliationResult).where(*where)
    )
    column = AccountAffiliationResult.created_at
    result = await db.execute(
        select(AccountAffiliationResult)
        .where(*where)
        .order_by(column.desc() if desc else column.asc())
        .offset(offset)
        .limit(take)
    )
    return [_affiliation_result_wire(row) for row in result.scalars().all()], int(
        total or 0
    )


async def record_affiliation_result(
    db: AsyncSession, spell: str, resource_identifier: str
) -> dict[str, Any]:
    row = await db.scalar(
        select(AccountAffiliationSpell).where(
            AccountAffiliationSpell.spell == spell,
            AccountAffiliationSpell.deleted_at.is_(None),
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "affiliation not found")
    if row.type == 0:
        raise BizError(CommonErr.INVALID_INPUT, "invite spells has no results")
    result = AccountAffiliationResult(
        resource_identifier=resource_identifier, spell_id=row.id
    )
    db.add(result)
    await db.flush()
    return _affiliation_result_wire(result)


async def activation_invite_consumed(
    db: AsyncSession, account_id: uuid.UUID
) -> bool:
    """该账号是否已消耗过注册邀请码（激活页据此显示「邀请已免除测试」并放开激活）。"""
    row = await db.scalar(
        select(AccountAffiliationResult.id)
        .join(
            AccountAffiliationSpell,
            AccountAffiliationSpell.id == AccountAffiliationResult.spell_id,
        )
        .where(
            AccountAffiliationResult.resource_identifier == str(account_id),
            AccountAffiliationResult.deleted_at.is_(None),
            AccountAffiliationSpell.type == 0,
            AccountAffiliationSpell.deleted_at.is_(None),
        )
    )
    return row is not None


async def consume_invite(
    db: AsyncSession, account_id: uuid.UUID, spell: str
) -> dict[str, Any]:
    """消费注册邀请码：按 ``max_usages`` 记一次使用，同一账号不能重复消耗。

    使用记录落在 ``AccountAffiliationResult``（此前只写 ``affected_at``，既无法区分
    是哪个账号、也完全不校验次数）。激活本身由调用方经 auth 端口写
    ``users.activated_at``。
    """
    row = await db.scalar(
        select(AccountAffiliationSpell).where(
            AccountAffiliationSpell.spell == spell,
            AccountAffiliationSpell.deleted_at.is_(None),
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "affiliation not found")
    if row.type != 0:
        raise BizError(CommonErr.INVALID_INPUT, "not a registration invite")
    resource = str(account_id)
    existing = await db.scalar(
        select(AccountAffiliationResult.id).where(
            AccountAffiliationResult.spell_id == row.id,
            AccountAffiliationResult.resource_identifier == resource,
            AccountAffiliationResult.deleted_at.is_(None),
        )
    )
    if existing is not None:
        raise BizError(CommonErr.CONFLICT, "invite already used")
    used = await db.scalar(
        select(func.count())
        .select_from(AccountAffiliationResult)
        .where(
            AccountAffiliationResult.spell_id == row.id,
            AccountAffiliationResult.deleted_at.is_(None),
        )
    )
    max_usages = (row.meta or {}).get("max_usages")
    if isinstance(max_usages, int) and int(used or 0) >= max_usages:
        raise BizError(CommonErr.CONFLICT, "invite exhausted")
    db.add(
        AccountAffiliationResult(
            resource_identifier=resource, spell_id=row.id
        )
    )
    if row.affected_at is None:
        row.affected_at = now_iso()
    await db.flush()
    return {
        "spell": row.spell,
        "account_id": resource,
        "usage_count": int(used or 0) + 1,
    }


# ---------------------------------------------------------------- 联系人


def _contact_wire(row: AccountContact) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "type": row.type,
        "verified_at": row.verified_at,
        "is_primary": row.is_primary,
        "is_public": row.is_public,
        "content": row.content,
        "account_id": str(row.account_id),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "deleted_at": row.deleted_at,
    }


async def list_contacts(db: AsyncSession, cur: CurrentUser) -> list[dict[str, Any]]:
    await _sync_bound_contacts(db, cur)
    result = await db.execute(
        select(AccountContact)
        .where(
            AccountContact.account_id == cur.id,
            AccountContact.deleted_at.is_(None),
        )
        .order_by(AccountContact.created_at.asc())
    )
    return [_contact_wire(row) for row in result.scalars().all()]


async def add_contact(
    db: AsyncSession, cur: CurrentUser, payload: ContactIn
) -> dict[str, Any]:
    row = AccountContact(
        account_id=cur.id,
        type=payload.type,
        content=payload.content,
        is_primary=False,
        is_public=False,
    )
    db.add(row)
    await db.flush()
    await log_action(db, cur.id, "contact.add")
    return _contact_wire(row)


async def _contact_lock(db: AsyncSession, uid: uuid.UUID) -> None:
    await db.execute(select(func.pg_catalog.pg_advisory_xact_lock(func.pg_catalog.hashtextextended(f"contacts:{uid}", 0))))


async def _sync_bound_contacts(db: AsyncSession, cur: CurrentUser) -> None:
    await _contact_lock(db, cur.id)
    for kind, content in [(0, cur.email), (1, cur.phone)]:
        if not content:
            continue
        row = await db.scalar(
            select(AccountContact).where(
                AccountContact.account_id == cur.id,
                AccountContact.type == kind,
                AccountContact.content == content,
                AccountContact.deleted_at.is_(None),
            )
        )
        if row is None:
            has_primary = await db.scalar(
                select(AccountContact.id)
                .where(
                    AccountContact.account_id == cur.id,
                    AccountContact.type == kind,
                    AccountContact.is_primary.is_(True),
                    AccountContact.deleted_at.is_(None),
                )
                .limit(1)
            )
            db.add(
                AccountContact(
                    account_id=cur.id,
                    type=kind,
                    content=content,
                    verified_at=now_iso(),
                    is_primary=has_primary is None,
                )
            )
        elif row.verified_at is None:
            # AUTH binding is authoritative proof; persist the time we observed it.
            row.verified_at = now_iso()
    await db.flush()


async def verify_contact(
    db: AsyncSession, cur: CurrentUser, contact_id: str, code: str | None = None
) -> None:
    from app.ports import contact_verification

    await _sync_bound_contacts(db, cur)
    row = await _owned_contact(db, cur, contact_id)
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "contact not found")
    if row.type not in (0, 1):
        raise BizError(CommonErr.INVALID_INPUT, "仅支持邮箱和手机验证码验证")
    await contact_verification.verify(
        user_id=str(cur.id),
        contact_id=str(row.id),
        channel="email" if row.type == 0 else "phone",
        contact=row.content,
        code=code,
    )
    if code:
        row.verified_at = now_iso()
        await db.flush()


async def _owned_contact(
    db: AsyncSession, cur: CurrentUser, contact_id: str
) -> AccountContact | None:
    if contact_id in {"email", "phone"}:
        kind = 0 if contact_id == "email" else 1
        content = cur.email if kind == 0 else cur.phone
        return await db.scalar(
            select(AccountContact)
            .where(
                AccountContact.account_id == cur.id,
                AccountContact.type == kind,
                AccountContact.content == content,
                AccountContact.deleted_at.is_(None),
            )
            .limit(1)
        )
    try:
        parsed = uuid.UUID(contact_id)
    except ValueError:
        return None
    row = await db.get(AccountContact, parsed)
    if row is None or row.account_id != cur.id or row.deleted_at is not None:
        return None
    return row


async def update_contact(
    db: AsyncSession,
    cur: CurrentUser,
    contact_id: str,
    *,
    mark_verified: bool = False,
    make_primary: bool = False,
    public: bool | None = None,
) -> None:
    await _sync_bound_contacts(db, cur)
    row = await _owned_contact(db, cur, contact_id)
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "contact not found")
    if mark_verified:
        raise BizError(CommonErr.INVALID_INPUT, "请先发送并核验验证码")
    if make_primary:
        if row.type in (0, 1) and row.verified_at is None:
            raise BizError(CommonErr.INVALID_INPUT, "请先验证联系方式")
        await db.execute(
            update(AccountContact)
            .where(
                AccountContact.account_id == cur.id,
                AccountContact.type == row.type,
                AccountContact.deleted_at.is_(None),
            )
            .values(is_primary=False)
        )
        row.is_primary = True
    if public is not None:
        row.is_public = public
    await db.flush()


async def delete_contact(db: AsyncSession, cur: CurrentUser, contact_id: str) -> None:
    row = await _owned_contact(db, cur, contact_id)
    if row is None:
        if contact_id in {"email", "phone"}:
            raise BizError(
                CommonErr.INVALID_INPUT,
                "绑定邮箱/电话请在账户安全设置中解绑",
            )
        raise BizError(CommonErr.NOT_FOUND, "contact not found")
    if (row.type == 0 and row.content == cur.email) or (
        row.type == 1 and row.content == cur.phone
    ):
        raise BizError(CommonErr.INVALID_INPUT, "绑定邮箱/电话请在账户安全设置中解绑")
    row.deleted_at = now_iso()
    await db.flush()


# ---------------------------------------------------------------- 连接


def _connection_wire(row: AccountConnection) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "account_id": str(row.account_id),
        "provider": row.provider,
        "provided_identifier": row.provided_identifier,
        "is_public": row.is_public,
        "meta": row.meta or {},
        "last_used_at": row.last_used_at,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "deleted_at": row.deleted_at,
    }


async def list_connections(
    db: AsyncSession, cur: CurrentUser
) -> list[dict[str, Any]]:
    result = await db.execute(
        select(AccountConnection)
        .where(
            AccountConnection.account_id == cur.id,
            AccountConnection.deleted_at.is_(None),
        )
        .order_by(AccountConnection.last_used_at.desc())
    )
    return [_connection_wire(row) for row in result.scalars().all()]


async def public_connections(
    db: AsyncSession, username: str
) -> list[dict[str, Any]]:
    snapshot = await get_user_snapshot_by_username(db, username=username)
    if snapshot is None:
        raise BizError(CommonErr.NOT_FOUND, "account not found")
    result = await db.execute(
        select(AccountConnection)
        .where(
            AccountConnection.account_id == snapshot.user_id,
            AccountConnection.is_public.is_(True),
            AccountConnection.deleted_at.is_(None),
        )
        .order_by(AccountConnection.last_used_at.desc())
    )
    return [
        {
            "provider": row.provider,
            "provided_identifier": row.provided_identifier,
            "url": None,
        }
        for row in result.scalars().all()
    ]


async def _owned_connection(
    db: AsyncSession, cur: CurrentUser, connection_id: uuid.UUID
) -> AccountConnection:
    row = await db.get(AccountConnection, connection_id)
    if (
        row is None
        or row.account_id != cur.id
        or row.deleted_at is not None
    ):
        raise BizError(CommonErr.NOT_FOUND, "connection not found")
    return row


async def set_connection_visibility(
    db: AsyncSession,
    cur: CurrentUser,
    connection_id: uuid.UUID,
    *,
    is_public: bool,
) -> None:
    row = await _owned_connection(db, cur, connection_id)
    row.is_public = is_public
    await db.flush()


async def delete_connection(
    db: AsyncSession, cur: CurrentUser, connection_id: uuid.UUID
) -> None:
    row = await _owned_connection(db, cur, connection_id)
    row.deleted_at = now_iso()
    await db.flush()


# ---------------------------------------------------------------- NFC 护照


def _tag_wire(row: AccountNfcTag) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "label": row.label,
        "is_active": row.is_active,
        "is_locked": row.is_locked,
        "is_encrypted": row.is_encrypted,
        "last_seen_at": row.last_seen_at,
        "created_at": row.created_at,
        "uid": row.uid,
    }


async def _account_payload(
    db: AsyncSession, snapshot: UserSnapshot | None, user_id: uuid.UUID, base_url: str
) -> dict[str, Any]:
    from app.modules.accounts.read_api import account_profiles

    return (await account_profiles(db, [user_id], base_url))[user_id]


async def list_my_tags(
    db: AsyncSession, user_id: uuid.UUID
) -> list[dict[str, Any]]:
    result = await db.execute(
        select(AccountNfcTag)
        .where(
            AccountNfcTag.owner_id == user_id,
            AccountNfcTag.deleted_at.is_(None),
        )
        .order_by(AccountNfcTag.created_at.desc())
    )
    return [_tag_wire(row) for row in result.scalars().all()]


async def _tag_by_id(db: AsyncSession, tag_id: str) -> AccountNfcTag | None:
    try:
        parsed = uuid.UUID(tag_id)
    except ValueError:
        return None
    row = await db.get(AccountNfcTag, parsed)
    if row is None or row.deleted_at is not None:
        return None
    return row


async def scan_result(
    db: AsyncSession,
    tag: AccountNfcTag,
    base_url: str,
    viewer_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    tag.last_seen_at = now_iso()
    await db.flush()
    snapshot = (
        await get_user_snapshot(db, user_id=tag.owner_id)
        if tag.owner_id is not None
        else None
    )
    account = (
        await _account_payload(db, snapshot, tag.owner_id, base_url)
        if tag.owner_id is not None
        else None
    )
    return {
        "id": str(tag.id),
        "account": account,
        "is_friend": tag.owner_id in await interaction_port.list_friends(db, viewer_id)
        if viewer_id is not None and tag.owner_id is not None
        else False,
        "is_claimed": tag.owner_id is not None,
        "actions": [] if tag.owner_id is not None else ["claim"],
    }


async def scan_tag(
    db: AsyncSession, tag_id: str, base_url: str, viewer_id: uuid.UUID | None = None
) -> dict[str, Any]:
    row = await _tag_by_id(db, tag_id)
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "tag not found")
    if not row.is_active:
        raise BizError(CommonErr.INVALID_INPUT, "tag inactive")
    return await scan_result(db, row, base_url, viewer_id)


async def scan_by_uid(
    db: AsyncSession, uid: str, base_url: str, viewer_id: uuid.UUID | None = None
) -> dict[str, Any]:
    row = await db.scalar(
        select(AccountNfcTag).where(
            AccountNfcTag.uid == uid.upper(), AccountNfcTag.deleted_at.is_(None)
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "tag not found")
    return await scan_result(db, row, base_url, viewer_id)


async def register_tag(
    db: AsyncSession, user_id: uuid.UUID, payload: NfcTagIn
) -> dict[str, Any]:
    uid = payload.uid.upper()
    existing = await db.scalar(
        select(AccountNfcTag).where(AccountNfcTag.uid == uid)
    )
    if existing is not None:
        raise BizError(CommonErr.CONFLICT, "tag already registered")
    row = AccountNfcTag(
        uid=uid, label=payload.label, owner_id=user_id, is_encrypted=False
    )
    db.add(row)
    await db.flush()
    await log_action(db, user_id, "nfc.register", meta={"tag": str(row.id)})
    return _tag_wire(row)


async def admin_register_tag(
    db: AsyncSession, cur: CurrentUser, payload: NfcAdminRegisterIn
) -> dict[str, Any]:
    uid = payload.uid.upper()
    existing = await db.scalar(
        select(AccountNfcTag).where(AccountNfcTag.uid == uid)
    )
    if existing is not None:
        existing.owner_id = payload.assigned_user_id
        existing.is_encrypted = True
        await db.flush()
        return _tag_wire(existing)
    row = AccountNfcTag(
        uid=uid,
        owner_id=payload.assigned_user_id,
        is_encrypted=True,
        is_locked=payload.sun_key is not None,
    )
    db.add(row)
    await db.flush()
    await log_action(db, cur.id, "nfc.admin_register", meta={"tag": str(row.id)})
    return _tag_wire(row)


async def update_tag(
    db: AsyncSession,
    user_id: uuid.UUID,
    tag_id: str,
    payload: NfcTagUpdate,
) -> dict[str, Any]:
    row = await _tag_by_id(db, tag_id)
    if row is None or row.owner_id != user_id:
        raise BizError(CommonErr.NOT_FOUND, "tag not found")
    data = payload.model_dump(exclude_unset=True)
    for field, value in data.items():
        setattr(row, field, value)
    await db.flush()
    return _tag_wire(row)


async def lock_tag(
    db: AsyncSession, user_id: uuid.UUID, tag_id: str
) -> None:
    row = await _tag_by_id(db, tag_id)
    if row is None or row.owner_id != user_id:
        raise BizError(CommonErr.NOT_FOUND, "tag not found")
    row.is_locked = True
    await db.flush()


async def delete_tag(
    db: AsyncSession, user_id: uuid.UUID, tag_id: str
) -> None:
    row = await _tag_by_id(db, tag_id)
    if row is None or row.owner_id != user_id:
        raise BizError(CommonErr.NOT_FOUND, "tag not found")
    row.deleted_at = now_iso()
    await db.flush()


async def claim_tag(
    db: AsyncSession, user_id: uuid.UUID, uid: str | None, record_id: str | None
) -> None:
    row: AccountNfcTag | None = None
    if record_id:
        row = await _tag_by_id(db, record_id)
    elif uid:
        row = await db.scalar(
            select(AccountNfcTag).where(
                AccountNfcTag.uid == uid.upper(),
                AccountNfcTag.deleted_at.is_(None),
            )
        )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "tag not found")
    if row.owner_id is not None and row.owner_id != user_id:
        raise BizError(CommonErr.CONFLICT, "tag already claimed")
    row.owner_id = user_id
    await db.flush()
    await log_action(db, user_id, "nfc.claim", meta={"tag": str(row.id)})


# ---------------------------------------------------------------- 徽章

_BADGE_MILESTONES = (5, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100)
_BADGE_COLORS = {
    5: "#4A90D9",
    10: "#3C9A5F",
    20: "#8A5BB8",
    30: "#C08A2E",
    40: "#C0524D",
    50: "#B8860B",
}


def badge_manifest() -> list[dict[str, Any]]:
    return [
        {
            "identifier": f"level.{milestone}",
            "label": f"Level {milestone}",
            "caption": None,
            "icon": "star",
            "color": _BADGE_COLORS.get(milestone, "#8A5BB8"),
            "icon_url": None,
            "localization_key": None,
            "category": "leveling",
            "series": None,
            "hidden": False,
        }
        for milestone in _BADGE_MILESTONES
    ]


def badge_rows(user_id: uuid.UUID, level: int) -> list[dict[str, Any]]:
    """按等级里程碑生成 ``SnAccountBadge`` 列表（未达标的里程碑不出现）。"""
    now = now_iso()
    return [
        {
            "id": f"level.{milestone}",
            "type": f"level.{milestone}",
            "label": f"Level {milestone}",
            "caption": None,
            "meta": {},
            "expired_at": None,
            "account_id": str(user_id),
            "created_at": now,
            "updated_at": now,
            "activated_at": None,
            "deleted_at": None,
        }
        for milestone in _BADGE_MILESTONES
        if milestone <= level
    ]


async def earned_badge(
    db: AsyncSession, user_id: uuid.UUID, badge_id: str
) -> dict[str, Any] | None:
    """用户当前等级已获得的徽章；未达标/不存在返回 None。"""
    _, level, _ = await points_port.experience_progress(db, user_id=user_id)
    return next(
        (row for row in badge_rows(user_id, level) if row["id"] == badge_id),
        None,
    )


async def account_badges(
    db: AsyncSession, user_id: uuid.UUID
) -> list[dict[str, Any]]:
    _, level, _ = await points_port.experience_progress(db, user_id=user_id)
    rows = badge_rows(user_id, level)
    # 用户选中的展示徽章来自 auth 快照；把它的 activated_at 标回对应行，前端据此
    # 显示「使用中」。
    snapshot = await get_user_snapshot(db, user_id=user_id)
    active = (snapshot.active_badge or {}) if snapshot is not None else {}
    active_id = active.get("id")
    active_at = active.get("activated_at")
    for row in rows:
        if row["id"] == active_id:
            row["activated_at"] = active_at
    return rows


# ---------------------------------------------------------------- 安全偏好

_SECURITY_MODES = frozenset({"default", "lockdown", "lockoff"})


async def get_security_mode(db: AsyncSession, user_id: uuid.UUID) -> str:
    row = await db.get(AccountSecurityPreference, user_id)
    return row.mode if row is not None else "default"


async def set_security_mode(
    db: AsyncSession, user_id: uuid.UUID, mode: Any
) -> dict[str, Any]:
    if mode not in _SECURITY_MODES:
        raise BizError(CommonErr.BAD_REQUEST, "invalid security mode")
    row = await db.get(AccountSecurityPreference, user_id)
    if row is None:
        db.add(AccountSecurityPreference(user_id=user_id, mode=mode))
    else:
        row.mode = mode
    await db.flush()
    return {"mode": mode}
