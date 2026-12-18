"""统一账号展示资料：身份来自 AUTH，成长、信用和联系人来自业务库。"""

import datetime
import uuid
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.accounts.models import AccountContact, AccountSocialCreditRecord
from app.modules.accounts.service import (
    CREDIT_BASELINE,
    _contact_wire,
    badge_rows,
    credit_level,
)
from app.ports import chat_identity, points


async def account_profiles(
    db: AsyncSession, ids: list[uuid.UUID], base_url: str
) -> dict[uuid.UUID, dict[str, Any]]:
    ids = list(dict.fromkeys(ids))
    if not ids:
        return {}
    identities = {}
    for start in range(0, len(ids), 100):
        batch = ids[start : start + 100]
        identities.update(
            {
                r["user_id"]: r
                for r in await chat_identity.profiles_by_user_ids(db, batch)
            }
        )
    earned = await points.experience_batch(db, ids)
    credits = dict(
        (
            await db.execute(
                select(
                    AccountSocialCreditRecord.account_id,
                    func.sum(AccountSocialCreditRecord.delta),
                )
                .where(
                    AccountSocialCreditRecord.account_id.in_(ids),
                    AccountSocialCreditRecord.deleted_at.is_(None),
                    (
                        AccountSocialCreditRecord.expired_at.is_(None)
                        | (
                            AccountSocialCreditRecord.expired_at
                            > datetime.datetime.now(datetime.UTC)
                        )
                    ),
                )
                .group_by(AccountSocialCreditRecord.account_id)
            )
        ).all()
    )
    contacts: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for contact in (
        await db.scalars(
            select(AccountContact).where(
                AccountContact.account_id.in_(ids),
                AccountContact.is_public.is_(True),
                AccountContact.deleted_at.is_(None),
            )
        )
    ).all():
        contacts.setdefault(contact.account_id, []).append(_contact_wire(contact))
    result = {}
    for uid in ids:
        identity = identities.get(uid, {})
        name = identity.get("username") or str(uid)
        stamp = identity.get("created_at") or datetime.datetime(
            1970, 1, 1, tzinfo=datetime.UTC
        )
        updated = identity.get("updated_at") or stamp
        exp, level, progress = earned[uid]
        credit = CREDIT_BASELINE + float(credits.get(uid, 0))
        avatar = identity.get("avatar")
        picture = (
            {
                "id": avatar,
                "name": "avatar",
                "mime_type": "image/*",
                "url": f"{base_url.rstrip('/')}/api/v1/auth/avatar/{uid}?v={avatar}",
            }
            if avatar
            else None
        )
        result[uid] = {
            "id": str(uid),
            "name": name,
            "nick": identity.get("nickname") or name,
            "language": "zh_CN",
            "region": "",
            "is_superuser": identity.get("account_level") == "admin"
            or identity.get("role") == "admin",
            "profile": {
                "id": str(uid),
                "bio": identity.get("bio") or "",
                "links": identity.get("contact_links") or [],
                "picture": picture,
                "active_badge": identity.get("active_badge"),
                "experience": exp,
                "level": level,
                "leveling_progress": progress,
                "social_credits": credit,
                "social_credits_level": credit_level(credit),
                "created_at": stamp,
                "updated_at": updated,
                "deleted_at": None,
            },
            "badges": badge_rows(uid, level),
            "contacts": contacts.get(uid, []),
            "activated_at": identity.get("activated_at"),
            "created_at": stamp,
            "updated_at": updated,
            "deleted_at": None,
        }
    return result


async def hydrate_accounts(db: AsyncSession, value: Any, base_url: str) -> Any:
    def account_id(v: dict[str, Any]) -> uuid.UUID | None:
        if not all(k in v for k in ("id", "name", "nick", "profile")) or not isinstance(
            v.get("profile"), dict
        ):
            return None
        try:
            return uuid.UUID(str(v["id"]))
        except (TypeError, ValueError):
            return None

    ids = set()

    def collect(v: Any) -> None:
        if isinstance(v, BaseModel):
            collect(v.model_dump())
        elif isinstance(v, dict):
            if (uid := account_id(v)) is not None:
                ids.add(uid)
            for key, child in v.items():
                if key not in {
                    "meta",
                    "embed_view",
                    "content",
                    "links",
                    "user_meta",
                }:
                    collect(child)
        elif isinstance(v, (list, tuple)):
            for child in v:
                collect(child)

    collect(value)
    profiles = await account_profiles(db, list(ids), base_url)

    def replace(v: Any) -> Any:
        if isinstance(v, BaseModel):
            return type(v).model_validate(replace(v.model_dump()))
        if isinstance(v, dict):
            if (uid := account_id(v)) is not None:
                data = profiles[uid]
                return {**v, **data, "profile": {**v["profile"], **data["profile"]}}
            return {
                k: child
                if k in {"meta", "embed_view", "content", "links", "user_meta"}
                else replace(child)
                for k, child in v.items()
            }
        if isinstance(v, list):
            return [replace(child) for child in v]
        if isinstance(v, tuple):
            return tuple(replace(child) for child in v)
        return v

    return replace(value)
