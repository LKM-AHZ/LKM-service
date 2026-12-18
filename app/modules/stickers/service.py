"""贴纸域业务实现：贴纸包/贴纸 CRUD、拥有权/排序、按前缀与短码查找。

出参按 desktop 的 ``SnSticker*`` 模型构造（裸 JSON）；发布者/账号展示复用 posts 域
（``_publisher_dict`` 与账号快照）以保证与帖子卡片一致。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import now_iso
from app.err import BizError, CommonErr
from app.modules.posts.service import _account_dict, _publisher_dict
from app.modules.publisher.models import Publisher
from app.modules.publisher.service import get_publisher, require_role
from app.modules.stickers.models import Sticker, StickerOwn, StickerPack
from app.modules.stickers.schemas import (
    BatchRenderingUpdate,
    OrderUpdate,
    PackCreate,
    PackUpdate,
    StickerCreate,
    StickerUpdate,
)
from app.ports.snapshot import get_user_snapshot_batch


def _parse_uuid(value: str | uuid.UUID | None) -> uuid.UUID | None:
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _file_ref(file_id: uuid.UUID | None) -> dict[str, Any] | None:
    if file_id is None:
        return None
    return {"id": str(file_id), "name": ""}


def _sticker_dict(sticker: Sticker) -> dict[str, Any]:
    return {
        "id": str(sticker.id),
        "slug": sticker.slug,
        "name": sticker.name,
        "image": _file_ref(sticker.image_id),
        "order": sticker.order,
        "size": sticker.size,
        "mode": sticker.mode,
        "pack_id": str(sticker.pack_id),
        "pack": None,
        "created_at": sticker.created_at,
        "updated_at": sticker.updated_at,
        "deleted_at": sticker.deleted_at,
    }


async def _publishers(
    db: AsyncSession, publisher_ids: list[uuid.UUID], base_url: str
) -> dict[uuid.UUID, dict[str, Any]]:
    if not publisher_ids:
        return {}
    from app.modules.publisher.models import ROLE_OWNER, PublisherMember

    rows = (
        await db.scalars(
            select(Publisher).where(Publisher.id.in_(publisher_ids))
        )
    ).all()
    owners = (
        await db.scalars(
            select(PublisherMember).where(
                PublisherMember.publisher_id.in_(publisher_ids),
                PublisherMember.role == ROLE_OWNER,
                PublisherMember.joined_at.is_not(None),
            )
        )
    ).all()
    owner_by_publisher = {owner.publisher_id: owner.account_id for owner in owners}
    snapshots = await get_user_snapshot_batch(
        db, user_ids=list({owner.account_id for owner in owners})
    )
    return {
        publisher.id: _publisher_dict(
            publisher,
            snapshots.get(owner_by_publisher.get(publisher.id, uuid.UUID(int=0))),
            base_url,
        )
        for publisher in rows
    }


def _pack_dict(
    pack: StickerPack,
    *,
    publisher: dict[str, Any] | None,
    stickers: list[Sticker] | None = None,
) -> dict[str, Any]:
    return {
        "id": str(pack.id),
        "name": pack.name,
        "description": pack.description,
        "prefix": pack.prefix,
        "publisher_id": str(pack.publisher_id),
        "icon": _file_ref(pack.icon_id),
        "publisher": publisher,
        "order": 0,
        "created_at": pack.created_at,
        "updated_at": pack.updated_at,
        "deleted_at": pack.deleted_at,
        "stickers": [_sticker_dict(sticker) for sticker in stickers or []],
    }


async def _pack_stickers(
    db: AsyncSession, pack_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[Sticker]]:
    if not pack_ids:
        return {}
    rows = (
        await db.scalars(
            select(Sticker)
            .where(
                Sticker.pack_id.in_(pack_ids), Sticker.deleted_at.is_(None)
            )
            .order_by(Sticker.order.asc(), Sticker.created_at.asc())
        )
    ).all()
    grouped: dict[uuid.UUID, list[Sticker]] = {}
    for row in rows:
        grouped.setdefault(row.pack_id, []).append(row)
    return grouped


async def _serialize_packs(
    db: AsyncSession,
    packs: list[StickerPack],
    base_url: str,
    *,
    include_stickers: bool,
) -> list[dict[str, Any]]:
    publishers = await _publishers(
        db, list({pack.publisher_id for pack in packs}), base_url
    )
    stickers = (
        await _pack_stickers(db, [pack.id for pack in packs])
        if include_stickers
        else {}
    )
    return [
        _pack_dict(
            pack,
            publisher=publishers.get(pack.publisher_id),
            stickers=stickers.get(pack.id, []),
        )
        for pack in packs
    ]


async def list_packs(
    db: AsyncSession,
    *,
    offset: int,
    take: int,
    publisher: Publisher | None,
    query: str | None,
    order: str | None,
) -> tuple[list[StickerPack], int]:
    stmt = select(StickerPack).where(StickerPack.deleted_at.is_(None))
    if publisher is not None:
        stmt = stmt.where(StickerPack.publisher_id == publisher.id)
    if query:
        like = f"%{query}%"
        stmt = stmt.where(
            or_(
                StickerPack.name.ilike(like),
                StickerPack.description.ilike(like),
                StickerPack.prefix.ilike(like),
            )
        )
    total = int(
        (await db.scalar(select(func.count()).select_from(stmt.subquery()))) or 0
    )
    if order == "usage":
        own_counts = (
            select(
                StickerOwn.pack_id,
                func.count().label("owns"),
            )
            .group_by(StickerOwn.pack_id)
            .subquery()
        )
        stmt = stmt.outerjoin(
            own_counts, own_counts.c.pack_id == StickerPack.id
        ).order_by(
            func.coalesce(own_counts.c.owns, 0).desc(),
            StickerPack.created_at.desc(),
        )
    else:
        stmt = stmt.order_by(StickerPack.created_at.desc())
    rows = (await db.scalars(stmt.offset(offset).limit(take))).all()
    return list(rows), total


async def get_pack(db: AsyncSession, pack_id: uuid.UUID) -> StickerPack:
    pack = await db.scalar(
        select(StickerPack).where(
            StickerPack.id == pack_id, StickerPack.deleted_at.is_(None)
        )
    )
    if pack is None:
        raise BizError(CommonErr.NOT_FOUND, "贴纸包不存在")
    return pack


async def pack_detail(
    db: AsyncSession, pack: StickerPack, base_url: str
) -> dict[str, Any]:
    return (await _serialize_packs(db, [pack], base_url, include_stickers=True))[0]


async def pack_by_prefix(
    db: AsyncSession, prefix: str, base_url: str
) -> dict[str, Any]:
    pack = await db.scalar(
        select(StickerPack).where(
            StickerPack.prefix == prefix, StickerPack.deleted_at.is_(None)
        )
    )
    if pack is None:
        raise BizError(CommonErr.NOT_FOUND, "贴纸包不存在")
    return await pack_detail(db, pack, base_url)


async def _require_pack_owner(
    db: AsyncSession, pack: StickerPack, account_id: uuid.UUID
) -> None:
    publisher = await db.scalar(
        select(Publisher).where(Publisher.id == pack.publisher_id)
    )
    if publisher is None:
        raise BizError(CommonErr.NOT_FOUND, "发布者不存在")
    await require_role(db, publisher, account_id, 0)


async def create_pack(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    publisher_name: str,
    payload: PackCreate,
    base_url: str,
) -> dict[str, Any]:
    publisher = await get_publisher(db, publisher_name)
    await require_role(db, publisher, account_id, 0)
    prefix = payload.prefix.strip()
    if not prefix:
        raise BizError(CommonErr.INVALID_INPUT, "前缀不能为空")
    pack = StickerPack(
        publisher_id=publisher.id,
        name=payload.name.strip(),
        description=payload.description,
        prefix=prefix,
        icon_id=_parse_uuid(payload.icon_id),
    )
    db.add(pack)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise BizError(CommonErr.CONFLICT, "该前缀已被占用") from None
    return await pack_detail(db, pack, base_url)


async def update_pack(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    pack: StickerPack,
    payload: PackUpdate,
    base_url: str,
) -> dict[str, Any]:
    await _require_pack_owner(db, pack, account_id)
    for field in ("name", "description", "prefix"):
        value = getattr(payload, field, None)
        if value is not None:
            setattr(pack, field, value.strip() if field == "prefix" else value)
    if payload.icon_id is not None:
        pack.icon_id = _parse_uuid(payload.icon_id)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise BizError(CommonErr.CONFLICT, "该前缀已被占用") from None
    return await pack_detail(db, pack, base_url)


async def delete_pack(
    db: AsyncSession, *, account_id: uuid.UUID, pack: StickerPack
) -> None:
    await _require_pack_owner(db, pack, account_id)
    now = now_iso()
    pack.deleted_at = now
    await db.execute(
        update(Sticker)
        .where(Sticker.pack_id == pack.id, Sticker.deleted_at.is_(None))
        .values(deleted_at=now)
    )
    await db.execute(delete(StickerOwn).where(StickerOwn.pack_id == pack.id))
    await db.commit()


async def pack_content(
    db: AsyncSession, pack: StickerPack
) -> list[dict[str, Any]]:
    stickers = (await _pack_stickers(db, [pack.id])).get(pack.id, [])
    return [_sticker_dict(sticker) for sticker in stickers]


async def get_sticker(
    db: AsyncSession, pack: StickerPack, sticker_id: uuid.UUID
) -> Sticker:
    sticker = await db.scalar(
        select(Sticker).where(
            Sticker.id == sticker_id,
            Sticker.pack_id == pack.id,
            Sticker.deleted_at.is_(None),
        )
    )
    if sticker is None:
        raise BizError(CommonErr.NOT_FOUND, "贴纸不存在")
    return sticker


async def create_sticker(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    pack: StickerPack,
    payload: StickerCreate,
) -> dict[str, Any]:
    await _require_pack_owner(db, pack, account_id)
    image_id = _parse_uuid(payload.image_id)
    if image_id is None:
        raise BizError(CommonErr.INVALID_INPUT, "图片不能为空")
    max_order = await db.scalar(
        select(func.coalesce(func.max(Sticker.order), 0)).where(
            Sticker.pack_id == pack.id, Sticker.deleted_at.is_(None)
        )
    )
    sticker = Sticker(
        pack_id=pack.id,
        slug=payload.slug.strip(),
        name=payload.name,
        image_id=image_id,
        order=int(max_order or 0) + 1,
        size=payload.size,
        mode=payload.mode,
    )
    db.add(sticker)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise BizError(CommonErr.CONFLICT, "该贴纸短码已存在") from None
    return _sticker_dict(sticker)


async def update_sticker(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    pack: StickerPack,
    sticker: Sticker,
    payload: StickerUpdate,
) -> dict[str, Any]:
    await _require_pack_owner(db, pack, account_id)
    if payload.slug is not None:
        sticker.slug = payload.slug.strip()
    if payload.name is not None:
        sticker.name = payload.name or None
    if payload.image_id is not None:
        image_id = _parse_uuid(payload.image_id)
        if image_id is None:
            raise BizError(CommonErr.INVALID_INPUT, "图片不能为空")
        sticker.image_id = image_id
    if payload.size is not None:
        sticker.size = payload.size
    if payload.mode is not None:
        sticker.mode = payload.mode
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise BizError(CommonErr.CONFLICT, "该贴纸短码已存在") from None
    return _sticker_dict(sticker)


async def delete_sticker(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    pack: StickerPack,
    sticker: Sticker,
) -> None:
    await _require_pack_owner(db, pack, account_id)
    sticker.deleted_at = now_iso()
    await db.commit()


async def reorder_stickers(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    pack: StickerPack,
    payload: OrderUpdate,
) -> None:
    await _require_pack_owner(db, pack, account_id)
    for item in payload.items:
        sticker_id = _parse_uuid(item.get("id"))
        order = item.get("order")
        if sticker_id is None or not isinstance(order, int):
            continue
        await db.execute(
            update(Sticker)
            .where(
                Sticker.id == sticker_id,
                Sticker.pack_id == pack.id,
            )
            .values(order=order)
        )
    await db.commit()


async def batch_rendering(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    pack: StickerPack,
    payload: BatchRenderingUpdate,
) -> None:
    await _require_pack_owner(db, pack, account_id)
    ids = [
        value
        for value in (_parse_uuid(item) for item in payload.sticker_ids)
        if value is not None
    ]
    if not ids:
        return
    values: dict[str, Any] = {}
    if payload.size is not None:
        values["size"] = payload.size
    if payload.mode is not None:
        values["mode"] = payload.mode
    if not values:
        return
    await db.execute(
        update(Sticker)
        .where(
            Sticker.pack_id == pack.id,
            Sticker.id.in_(ids),
            Sticker.deleted_at.is_(None),
        )
        .values(**values)
    )
    await db.commit()


# ── 拥有权 ────────────────────────────────────────────────────────────


async def own_status(
    db: AsyncSession, *, account_id: uuid.UUID, pack: StickerPack
) -> None:
    row = await db.scalar(
        select(StickerOwn).where(
            StickerOwn.account_id == account_id, StickerOwn.pack_id == pack.id
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "未拥有该贴纸包")


async def acquire(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    pack: StickerPack,
    base_url: str,
) -> dict[str, Any]:
    row = await db.scalar(
        select(StickerOwn).where(
            StickerOwn.account_id == account_id, StickerOwn.pack_id == pack.id
        )
    )
    if row is None:
        max_order = await db.scalar(
            select(func.coalesce(func.max(StickerOwn.order), 0)).where(
                StickerOwn.account_id == account_id
            )
        )
        row = StickerOwn(
            account_id=account_id,
            pack_id=pack.id,
            order=int(max_order or 0) + 1,
        )
        db.add(row)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            row = await db.scalar(
                select(StickerOwn).where(
                    StickerOwn.account_id == account_id,
                    StickerOwn.pack_id == pack.id,
                )
            )
    snapshot = (
        await get_user_snapshot_batch(db, user_ids=[account_id])
    ).get(account_id)
    account = _account_dict(
        snapshot,
        account_id,
        timestamp=row.created_at if row is not None else now_iso(),
        base_url=base_url,
    )
    pack_out = await pack_detail(db, pack, base_url)
    return {
        "id": str(row.id) if row is not None else str(uuid.uuid4()),
        "pack_id": str(pack.id),
        "pack": pack_out,
        "account_id": str(account_id),
        "account": account,
        "order": row.order if row is not None else 0,
        "created_at": row.created_at if row is not None else now_iso(),
        "updated_at": row.updated_at if row is not None else now_iso(),
        "deleted_at": None,
    }


async def release(
    db: AsyncSession, *, account_id: uuid.UUID, pack: StickerPack
) -> None:
    await db.execute(
        delete(StickerOwn).where(
            StickerOwn.account_id == account_id, StickerOwn.pack_id == pack.id
        )
    )
    await db.commit()


async def my_ownerships(
    db: AsyncSession, *, account_id: uuid.UUID, base_url: str
) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(StickerOwn)
            .join(StickerPack, StickerPack.id == StickerOwn.pack_id)
            .where(
                StickerOwn.account_id == account_id,
                StickerPack.deleted_at.is_(None),
            )
            .order_by(StickerOwn.order.asc(), StickerOwn.created_at.asc())
        )
    ).scalars().all()
    packs = [await get_pack(db, row.pack_id) for row in rows]
    serialized = await _serialize_packs(
        db, packs, base_url, include_stickers=True
    )
    snapshot = (
        await get_user_snapshot_batch(db, user_ids=[account_id])
    ).get(account_id)
    account = _account_dict(
        snapshot,
        account_id,
        timestamp=now_iso(),
        base_url=base_url,
    )
    return [
        {
            "id": str(row.id),
            "pack_id": str(row.pack_id),
            "pack": pack,
            "account_id": str(account_id),
            "account": account,
            "order": row.order,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
            "deleted_at": None,
        }
        for row, pack in zip(rows, serialized, strict=True)
    ]


async def reorder_owns(
    db: AsyncSession,
    *,
    account_id: uuid.UUID,
    payload: OrderUpdate,
) -> None:
    for item in payload.items:
        own_id = _parse_uuid(item.get("id"))
        order = item.get("order")
        if own_id is None or not isinstance(order, int):
            continue
        await db.execute(
            update(StickerOwn)
            .where(
                StickerOwn.id == own_id,
                StickerOwn.account_id == account_id,
            )
            .values(order=order)
        )
    await db.commit()


# ── 查找 ──────────────────────────────────────────────────────────────


async def lookup(
    db: AsyncSession, identifier: str, base_url: str
) -> dict[str, Any]:
    key = identifier.strip()
    sticker: Sticker | None = None
    if "+" in key:
        prefix, slug = key.split("+", 1)
        pack = await db.scalar(
            select(StickerPack).where(
                StickerPack.prefix == prefix, StickerPack.deleted_at.is_(None)
            )
        )
        if pack is not None:
            sticker = await db.scalar(
                select(Sticker).where(
                    Sticker.pack_id == pack.id,
                    Sticker.slug == slug,
                    Sticker.deleted_at.is_(None),
                )
            )
    else:
        sticker_id = _parse_uuid(key)
        if sticker_id is not None:
            sticker = await db.scalar(
                select(Sticker).where(
                    Sticker.id == sticker_id, Sticker.deleted_at.is_(None)
                )
            )
    if sticker is None:
        raise BizError(CommonErr.NOT_FOUND, "贴纸不存在")
    pack = await db.scalar(
        select(StickerPack).where(StickerPack.id == sticker.pack_id)
    )
    data = _sticker_dict(sticker)
    if pack is not None:
        publishers = await _publishers(db, [pack.publisher_id], base_url)
        data["pack"] = _pack_dict(
            pack, publisher=publishers.get(pack.publisher_id)
        )
    return data


async def search(
    db: AsyncSession,
    *,
    query: str,
    offset: int,
    take: int,
) -> list[dict[str, Any]]:
    like = f"%{query}%"
    rows = (
        await db.scalars(
            select(Sticker)
            .where(
                Sticker.deleted_at.is_(None),
                or_(Sticker.slug.ilike(like), Sticker.name.ilike(like)),
            )
            .order_by(Sticker.created_at.desc())
            .offset(offset)
            .limit(take)
        )
    ).all()
    return [_sticker_dict(row) for row in rows]


async def sticker_stats(
    db: AsyncSession, publisher_ids: list[uuid.UUID]
) -> tuple[int, int]:
    """发布者的贴纸包数与贴纸数（创作者中心统计用）。"""
    if not publisher_ids:
        return 0, 0
    packs = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(StickerPack)
                .where(
                    StickerPack.publisher_id.in_(publisher_ids),
                    StickerPack.deleted_at.is_(None),
                )
            )
        )
        or 0
    )
    stickers = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(Sticker)
                .join(StickerPack, StickerPack.id == Sticker.pack_id)
                .where(
                    StickerPack.publisher_id.in_(publisher_ids),
                    StickerPack.deleted_at.is_(None),
                    Sticker.deleted_at.is_(None),
                )
            )
        )
        or 0
    )
    return packs, stickers


async def autocomplete_stickers(db: AsyncSession, prefix: str) -> list[dict[str, Any]]:
    code = StickerPack.prefix + "+" + Sticker.slug
    escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = (await db.execute(select(Sticker, StickerPack).join(
        StickerPack, Sticker.pack_id == StickerPack.id
    ).where(Sticker.deleted_at.is_(None), StickerPack.deleted_at.is_(None),
            or_(code.ilike(escaped + "%", escape="\\"), Sticker.slug.ilike(escaped + "%", escape="\\")))
      .order_by(StickerPack.prefix, Sticker.slug).limit(20))).all()
    return [{"type": "sticker", "keyword": f":{pack.prefix}+{sticker.slug}:",
             "data": _sticker_dict(sticker)} for sticker, pack in rows]
