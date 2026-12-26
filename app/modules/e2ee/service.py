"""E2EE / MLS 控制面服务：KeyPackage 池、群组元数据、信封建箱、reshare。

服务端不解析任何 MLS 密文，只做一次性 KeyPackage 分发、按设备投递与元数据保存。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import now_iso
from app.err import BizError, CommonErr
from app.modules.e2ee.models import (
    E2eeDevice,
    E2eeEnvelope,
    E2eeGroup,
    E2eeGroupDevice,
    E2eeKeyPackage,
    E2eeReshareRequired,
)
from app.modules.e2ee.schemas import (
    BootstrapIn,
    CommitFanoutIn,
    GroupCommitIn,
    GroupInfoIn,
    GroupResetIn,
    KeyPackageIn,
    ReshareIn,
    WelcomeFanoutIn,
)

_MIN_KEY_PACKAGES = 3


async def _push_e2ee_event(
    account_ids: set[uuid.UUID], event: str, group_id: str
) -> None:
    """把 MLS 控制面事件推给受影响账号（fail-open，Redis 缺失时静默）。"""
    from app.ws.broker import publish_notification_bulk

    await publish_notification_bulk(account_ids, {"event": event, "group_id": group_id})


async def _insert_envelopes(db: AsyncSession, rows: list[dict[str, Any]]) -> None:
    """多行一次插入（每行一台目标设备）；空批次直接返回。"""
    if not rows:
        return
    await db.execute(insert(E2eeEnvelope).values(rows))
    await db.flush()


async def _get_or_create_device(
    db: AsyncSession, account_id: uuid.UUID, device_id: str
) -> E2eeDevice:
    row = await db.scalar(
        select(E2eeDevice).where(
            E2eeDevice.account_id == account_id,
            E2eeDevice.device_id == device_id,
        )
    )
    if row is None:
        row = E2eeDevice(account_id=account_id, device_id=device_id)
        db.add(row)
        await db.flush()
    elif row.revoked_at is not None:
        row.revoked_at = None
    return row


async def upload_key_package(
    db: AsyncSession, account_id: uuid.UUID, payload: KeyPackageIn
) -> None:
    await _get_or_create_device(db, account_id, payload.device_id)
    db.add(
        E2eeKeyPackage(
            account_id=account_id,
            device_id=payload.device_id,
            key_package=payload.key_package,
        )
    )
    await db.flush()


async def take_device_key_packages(
    db: AsyncSession, account_id: uuid.UUID
) -> list[dict[str, Any]]:
    """每台设备取一条未消费 KeyPackage，取走即标记消费。"""
    rows = (
        await db.scalars(
            select(E2eeKeyPackage)
            .where(
                E2eeKeyPackage.account_id == account_id,
                E2eeKeyPackage.consumed_at.is_(None),
            )
            .order_by(E2eeKeyPackage.created_at.desc())
        )
    ).all()
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    now = now_iso()
    for row in rows:
        if row.device_id in seen:
            continue
        seen.add(row.device_id)
        row.consumed_at = now
        out.append({"device_id": row.device_id, "key_package": row.key_package})
    if out:
        await db.flush()
    return out


async def revoke_device(
    db: AsyncSession, account_id: uuid.UUID, device_id: str
) -> None:
    row = await db.scalar(
        select(E2eeDevice).where(
            E2eeDevice.account_id == account_id,
            E2eeDevice.device_id == device_id,
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "device not found")
    row.revoked_at = now_iso()
    await db.flush()


async def _available_counts(
    db: AsyncSession, account_ids: list[uuid.UUID]
) -> dict[str, dict[str, int]]:
    """``{account_id: {device_id: count}}``——每账号每设备的未消费 KeyPackage 数。"""
    if not account_ids:
        return {}
    rows = (
        await db.execute(
            select(
                E2eeKeyPackage.account_id,
                E2eeKeyPackage.device_id,
                func.count(E2eeKeyPackage.id),
            )
            .where(
                E2eeKeyPackage.account_id.in_(account_ids),
                E2eeKeyPackage.consumed_at.is_(None),
            )
            .group_by(E2eeKeyPackage.account_id, E2eeKeyPackage.device_id)
        )
    ).all()
    out: dict[str, dict[str, int]] = {}
    for account_id, device_id, count in rows:
        out.setdefault(str(account_id), {})[device_id] = int(count)
    return out


async def key_package_status(
    db: AsyncSession, account_id: uuid.UUID, current_device_id: str | None
) -> dict[str, Any]:
    per_device = (await _available_counts(db, [account_id])).get(str(account_id), {})
    if current_device_id and current_device_id not in per_device:
        per_device[current_device_id] = 0
    needing = [
        {"device_id": device_id, "available_count": count}
        for device_id, count in per_device.items()
        if count < _MIN_KEY_PACKAGES
    ]
    return {
        "needs_more_kps": bool(needing),
        "devices_needing_kps": needing,
    }


async def users_ready(
    db: AsyncSession, account_ids: list[uuid.UUID]
) -> list[dict[str, Any]]:
    counts = await _available_counts(db, account_ids)
    out = []
    for account_id in account_ids:
        total = sum(counts.get(str(account_id), {}).values())
        out.append(
            {
                "account_id": str(account_id),
                "is_ready": total > 0,
                "available_key_packages": total,
            }
        )
    return out


async def user_ready(db: AsyncSession, account_id: uuid.UUID) -> dict[str, Any]:
    counts = await _available_counts(db, [account_id])
    total = sum(counts.get(str(account_id), {}).values())
    return {"is_ready": total > 0}


# ── 群组元数据 ──────────────────────────────────────────────────────────
def group_json(row: E2eeGroup) -> dict[str, Any]:
    return {
        "group_id": row.group_id,
        "epoch": row.epoch,
        "state_version": row.state_version,
        "meta": {"bootstrap_device_id": row.bootstrap_device_id},
        "group_info": row.group_info,
        "ratchet_tree": row.ratchet_tree,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _room_id_of(group_id: str) -> str | None:
    return group_id[5:] if group_id.startswith("room:") else None


async def _get_group(db: AsyncSession, group_id: str) -> E2eeGroup | None:
    return await db.scalar(select(E2eeGroup).where(E2eeGroup.group_id == group_id))


async def _ensure_group(
    db: AsyncSession, group_id: str, *, bootstrap_device_id: str | None
) -> E2eeGroup:
    row = await _get_group(db, group_id)
    if row is None:
        row = E2eeGroup(
            group_id=group_id,
            chat_room_id=_room_id_of(group_id),
            bootstrap_device_id=bootstrap_device_id,
        )
        db.add(row)
        await db.flush()
    return row


async def bootstrap_group(
    db: AsyncSession, group_id: str, payload: BootstrapIn
) -> dict[str, Any]:
    device_id = None
    if payload.meta and isinstance(payload.meta.get("bootstrap_device_id"), str):
        device_id = payload.meta["bootstrap_device_id"]
    row = await _ensure_group(db, group_id, bootstrap_device_id=device_id)
    return group_json(row)


async def commit_group(
    db: AsyncSession,
    group_id: str,
    payload: GroupCommitIn,
    device_id: str | None,
) -> dict[str, Any]:
    row = await _ensure_group(db, group_id, bootstrap_device_id=device_id)
    row.epoch = max(row.epoch, payload.epoch)
    row.state_version += 1
    await db.flush()
    return {
        "group_id": row.group_id,
        "epoch": row.epoch,
        "state_version": row.state_version,
    }


async def welcome_fanout(
    db: AsyncSession, group_id: str, payload: WelcomeFanoutIn
) -> None:
    for item in payload.payloads:
        await _get_or_create_device(
            db, payload.recipient_account_id, item.recipient_device_id
        )
    # One multi-row INSERT for the whole welcome batch; the per-row add loop
    # issued one statement per recipient device.
    await _insert_envelopes(
        db,
        [
            {
                "group_id": group_id,
                "recipient_account_id": payload.recipient_account_id,
                "recipient_device_id": item.recipient_device_id,
                "type": 5,
                "ciphertext": item.ciphertext,
                "header": item.header,
                "meta": item.meta,
                "client_message_id": item.client_message_id,
            }
            for item in payload.payloads
        ],
    )
    await _push_e2ee_event({payload.recipient_account_id}, "e2ee.envelope", group_id)


async def _group_recipients(
    db: AsyncSession, group_id: str, sender_device_id: str | None
) -> list[E2eeGroupDevice]:
    rows = (
        await db.scalars(
            select(E2eeGroupDevice).where(E2eeGroupDevice.group_id == group_id)
        )
    ).all()
    return [row for row in rows if row.device_id != sender_device_id]


async def commit_fanout(
    db: AsyncSession,
    group_id: str,
    payload: CommitFanoutIn,
    sender_device_id: str | None,
) -> None:
    row = await _get_group(db, group_id)
    if row is not None:
        row.epoch = max(row.epoch, payload.epoch)
    recipients = await _group_recipients(db, group_id, sender_device_id)
    meta = dict(payload.meta or {})
    meta.setdefault("epoch", payload.epoch)
    await _insert_envelopes(
        db,
        [
            {
                "group_id": group_id,
                "recipient_account_id": recipient.account_id,
                "recipient_device_id": recipient.device_id,
                "type": 4,
                "ciphertext": payload.ciphertext,
                "header": payload.header,
                "meta": meta,
                "client_message_id": payload.client_message_id,
            }
            for recipient in recipients
        ],
    )
    await _push_e2ee_event(
        {recipient.account_id for recipient in recipients},
        "e2ee.envelope",
        group_id,
    )


async def put_group_info(
    db: AsyncSession,
    group_id: str,
    payload: GroupInfoIn,
    device_id: str | None,
) -> None:
    row = await _ensure_group(db, group_id, bootstrap_device_id=device_id)
    row.group_info = payload.group_info
    row.ratchet_tree = payload.ratchet_tree
    row.epoch = max(row.epoch, payload.epoch)
    await db.flush()


async def get_group_info(db: AsyncSession, group_id: str) -> dict[str, Any]:
    row = await _get_group(db, group_id)
    if row is None or not row.group_info:
        raise BizError(CommonErr.NOT_FOUND, "group info not found")
    return {
        "group_info": row.group_info,
        "ratchet_tree": row.ratchet_tree,
        "epoch": row.epoch,
    }


async def mark_reshare(
    db: AsyncSession,
    account_id: uuid.UUID,
    group_id: str,
    payload: ReshareIn,
) -> None:
    target = payload.target_account_id or account_id
    row = await db.get(E2eeReshareRequired, (target, group_id))
    if row is None:
        row = E2eeReshareRequired(account_id=target, group_id=group_id)
        db.add(row)
    row.reason = payload.reason
    row.epoch = payload.epoch
    await db.flush()


async def list_reshare(db: AsyncSession, account_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(E2eeReshareRequired).where(
                E2eeReshareRequired.account_id == account_id
            )
        )
    ).all()
    return [
        {
            "mls_group_id": row.group_id,
            "group_id": row.group_id,
            "reason": row.reason,
            "epoch": row.epoch,
            "created_at": row.created_at,
        }
        for row in rows
    ]


async def complete_reshare(
    db: AsyncSession, account_id: uuid.UUID, group_id: str
) -> None:
    await db.execute(
        delete(E2eeReshareRequired).where(
            E2eeReshareRequired.account_id == account_id,
            E2eeReshareRequired.group_id == group_id,
        )
    )


async def reset_group(db: AsyncSession, group_id: str, payload: GroupResetIn) -> None:
    row = await _get_group(db, group_id)
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "group not found")
    row.epoch = payload.new_epoch
    row.state_version = payload.state_version
    row.group_info = None
    row.ratchet_tree = None
    await db.execute(
        delete(E2eeGroupDevice).where(E2eeGroupDevice.group_id == group_id)
    )
    await db.flush()


# ── 信封 / 设备登记 ─────────────────────────────────────────────────────
async def pending_envelopes(
    db: AsyncSession, device_id: str, account_id: uuid.UUID | None = None
) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(E2eeEnvelope)
            .where(
                E2eeEnvelope.recipient_device_id == device_id,
                *(
                    [E2eeEnvelope.recipient_account_id == account_id]
                    if account_id
                    else []
                ),
                E2eeEnvelope.acked_at.is_(None),
            )
            .order_by(E2eeEnvelope.created_at)
        )
    ).all()
    return [
        {
            "id": str(row.id),
            "type": row.type,
            "ciphertext": row.ciphertext,
            "group_id": row.group_id,
            "header": row.header,
            "meta": row.meta,
            "client_message_id": row.client_message_id,
            "created_at": row.created_at,
        }
        for row in rows
    ]


async def ack_envelope(
    db: AsyncSession,
    envelope_id: uuid.UUID,
    device_id: str,
    account_id: uuid.UUID | None = None,
) -> None:
    row = await db.scalar(
        select(E2eeEnvelope).where(
            E2eeEnvelope.id == envelope_id,
            E2eeEnvelope.recipient_device_id == device_id,
            *([E2eeEnvelope.recipient_account_id == account_id] if account_id else []),
        )
    )
    if row is None or row.acked_at is not None:
        return
    row.acked_at = now_iso()
    await db.flush()


async def register_group_device(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    room_id: str,
    device_id: str,
    epoch: int,
) -> None:
    group_id = f"room:{room_id}"
    await _get_or_create_device(db, account_id, device_id)
    row = await db.get(E2eeGroupDevice, (group_id, device_id))
    if row is None:
        db.add(
            E2eeGroupDevice(
                group_id=group_id,
                device_id=device_id,
                account_id=account_id,
                epoch=epoch,
            )
        )
    else:
        row.epoch = epoch
        row.account_id = account_id
    await db.flush()


async def message_fanout(
    db: AsyncSession,
    account_id: uuid.UUID,
    device_id: str,
    group_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    from app.ports.chat_access import is_member

    group = await db.scalar(
        select(E2eeGroup).where(E2eeGroup.group_id == group_id).with_for_update()
    )
    if group is None or group.chat_room_id is None:
        raise BizError(CommonErr.NOT_FOUND, "chat group not found")
    if not await is_member(db, group.chat_room_id, account_id):
        raise BizError(CommonErr.FORBIDDEN)
    sender = await db.scalar(
        select(E2eeDevice).where(
            E2eeDevice.account_id == account_id,
            E2eeDevice.device_id == device_id,
            E2eeDevice.revoked_at.is_(None),
        )
    )
    enrollment = await db.get(E2eeGroupDevice, (group_id, device_id))
    if sender is None or enrollment is None or enrollment.account_id != account_id:
        raise BizError(CommonErr.FORBIDDEN, "device is not enrolled in group")
    encryption = payload.get("encryption_meta")
    if (
        not isinstance(encryption, dict)
        or not isinstance(encryption.get("ciphertext"), str)
        or not encryption["ciphertext"]
    ):
        raise BizError(CommonErr.INVALID_INPUT, "missing encrypted payload")
    client_id = payload.get("client_message_id")
    if not isinstance(client_id, str) or not client_id or len(client_id) > 128:
        raise BizError(CommonErr.INVALID_INPUT, "client_message_id required")
    if encryption.get("epoch") != group.epoch:
        raise BizError(CommonErr.INVALID_INPUT, "stale MLS epoch")
    recipients = await _group_recipients(db, group_id, device_id)
    rows: list[dict[str, Any]] = []
    for recipient in recipients:
        if not await is_member(db, group.chat_room_id, recipient.account_id):
            continue
        device = await db.scalar(
            select(E2eeDevice).where(
                E2eeDevice.account_id == recipient.account_id,
                E2eeDevice.device_id == recipient.device_id,
                E2eeDevice.revoked_at.is_(None),
            )
        )
        if device is None:
            continue
        dedup_id = f"{account_id}:{device_id}:{client_id}"
        exists = await db.scalar(
            select(E2eeEnvelope.id).where(
                E2eeEnvelope.group_id == group_id,
                E2eeEnvelope.recipient_account_id == recipient.account_id,
                E2eeEnvelope.recipient_device_id == recipient.device_id,
                E2eeEnvelope.client_message_id == client_id,
                E2eeEnvelope.meta["sender"].as_string() == str(account_id),
            )
        )
        if exists is not None:
            continue
        rows.append(
            {
                "group_id": group_id,
                "recipient_account_id": recipient.account_id,
                "recipient_device_id": recipient.device_id,
                "type": 1,
                "ciphertext": encryption["ciphertext"],
                "header": encryption.get("header"),
                "client_message_id": client_id,
                "meta": {
                    "epoch": group.epoch,
                    "sender": str(account_id),
                    "dedup_id": dedup_id,
                },
            }
        )
    await _insert_envelopes(db, rows)
    await db.commit()
    await _push_e2ee_event(
        {row["recipient_account_id"] for row in rows}, "e2ee.envelope", group_id
    )
    return {"delivered": len(rows), "client_message_id": client_id}
