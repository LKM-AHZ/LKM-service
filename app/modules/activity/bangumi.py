"""Bangumi PAT binding and three-way collection synchronization.

Official contract: https://github.com/bangumi/api/blob/master/open-api/v0.yaml
Only collections dedicated to this connector are changed; private remote entries
remain private locally. The API token never appears in responses or error text.
"""

import base64
import datetime
import hashlib
import hmac
import uuid
from typing import Any

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import String, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.base import now_iso
from app.err import BizError, CommonErr
from app.modules.activity.models import (
    ActivityBangumiConnection,
    ActivityCatalogItem,
    ActivityCollection,
    ActivityCollectionItem,
)
from app.secrets import reveal

STATUS = {1: "plan_to_watch", 2: "completed", 3: "watching", 4: "on_hold", 5: "dropped"}
DOMAINS = {1: "book", 2: "anime", 3: "music", 4: "game", 6: "tv"}


def _cipher() -> Fernet:
    key = hmac.new(
        reveal(settings.totp_encryption_key).encode(),
        b"lkm:bangumi-token:v1",
        hashlib.sha256,
    ).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def client(token: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url="https://api.bgm.tv/v0/",
        timeout=15,
        headers={
            "Authorization": f"Bearer {token}",
            "User-Agent": "LKM-Website/1.0 (https://github.com/LKM-AHZ/LKM-Website)",
        },
    )


async def _get_all(api: httpx.AsyncClient, path: str, **params: Any) -> list[dict]:
    result = []
    for offset in range(0, 100000, 100):
        response = await api.get(
            path, params={"limit": 100, "offset": offset, **params}
        )
        response.raise_for_status()
        page = response.json()
        batch = page["data"]
        if not isinstance(batch, list):
            raise ValueError("invalid page")
        result.extend(batch)
        if len(result) >= page["total"]:
            return result
        if len(batch) < 100:
            raise ValueError("incomplete collection page")
    raise ValueError("collection pagination limit exceeded")


async def connection_json(
    db: AsyncSession, row: ActivityBangumiConnection | None
) -> dict:
    from app.modules.activity.service import bangumi_json

    result = bangumi_json(row)
    if row is not None:
        collections = (
            await db.execute(
                select(ActivityCollection, func.count(ActivityCollectionItem.id))
                .outerjoin(
                    ActivityCollectionItem,
                    ActivityCollectionItem.collection_id == ActivityCollection.id,
                )
                .where(
                    ActivityCollection.account_id == row.account_id,
                    ActivityCollection.kind == "bangumi",
                )
                .group_by(ActivityCollection.id)
                .order_by(ActivityCollection.domain)
            )
        ).all()
        result["collections"] = [
            {
                "domain": c.domain,
                "collection_id": str(c.id),
                "name": c.name,
                "scope": "private",
                "items": int(count),
            }
            for c, count in collections
        ]
    return result


async def connect(db: AsyncSession, account_id: uuid.UUID, token: str) -> dict:
    try:
        async with client(token) as api:
            response = await api.get("me")
            response.raise_for_status()
            profile = response.json()
            remote_id = str(profile["id"])
            if not remote_id.isdigit():
                raise ValueError("invalid Bangumi user id")
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise BizError(
            CommonErr.INVALID_INPUT, "Bangumi token verification failed"
        ) from None
    row = await db.get(ActivityBangumiConnection, account_id)
    if row is None:
        row = ActivityBangumiConnection(account_id=account_id)
        db.add(row)
    if row.remote_user_id != remote_id:
        await db.execute(
            update(ActivityCollection)
            .where(
                ActivityCollection.account_id == account_id,
                ActivityCollection.kind == "bangumi",
            )
            .values(kind="bangumi_archived")
        )
        row.sync_state = {}
    row.access_token_encrypted = _cipher().encrypt(token.encode()).decode()
    row.remote_user_id, row.remote_username = (
        remote_id,
        str(profile.get("username", remote_id)),
    )
    row.nickname = profile.get("nickname", "")
    row.avatar_url = (profile.get("avatar") or {}).get("large", "")
    row.linked, row.linked_at, row.last_error = True, now_iso(), None
    await db.flush()
    return await connection_json(db, row)


def _remote_value(value: dict) -> dict:
    return {
        "type": int(value.get("type", 1)),
        "rate": int(value.get("rate", 0)),
        "comment": value.get("comment") or "",
        "ep_status": int(value.get("ep_status", 0)),
        "vol_status": int(value.get("vol_status", 0)),
    }


def _local_value(item: ActivityCollectionItem) -> dict:
    return {
        "type": next(
            (key for key, status in STATUS.items() if status == item.status), 1
        ),
        "rate": item.rating or 0,
        "comment": item.note or "",
        "ep_status": item.progress or 0,
        "vol_status": item.volume_progress or 0,
    }


async def _push(
    api: httpx.AsyncClient,
    subject_id: str,
    value: dict,
    subject_type: int,
    *,
    private: bool = True,
) -> None:
    body = {k: v for k, v in value.items() if k not in {"ep_status", "vol_status"}}
    body["private"] = private
    if subject_type == 1:
        body.update(ep_status=value["ep_status"], vol_status=value["vol_status"])
    response = await api.post(f"users/-/collections/{subject_id}", json=body)
    response.raise_for_status()
    if subject_type not in {2, 6}:
        return
    episodes = await _get_all(
        api, f"users/-/collections/{subject_id}/episodes", episode_type=0
    )
    for watched, status in ((True, 2), (False, 0)):
        ids = [
            e["episode"]["id"]
            for e in episodes
            if (e["episode"]["sort"] <= value["ep_status"]) == watched
            and e["type"] != status
        ]
        for start in range(0, len(ids), 100):
            response = await api.patch(
                f"users/-/collections/{subject_id}/episodes",
                json={"episode_id": ids[start : start + 100], "type": status},
            )
            response.raise_for_status()


async def sync(db: AsyncSession, account_id: uuid.UUID) -> dict:
    row = await db.scalar(
        select(ActivityBangumiConnection)
        .where(ActivityBangumiConnection.account_id == account_id)
        .with_for_update()
    )
    counts = dict.fromkeys(
        ("pulled", "pushed", "removed", "conflicts", "skipped", "failed"), 0
    )
    if row is not None and not row.sync_enabled:
        return counts
    if row is None or not row.linked or not row.access_token_encrypted:
        raise BizError(CommonErr.INVALID_INPUT, "Connect a Bangumi account first")
    baseline, next_state = dict(row.sync_state or {}), {}
    try:
        token = _cipher().decrypt(row.access_token_encrypted.encode()).decode()
        async with client(token) as api:
            remote = {
                str(item["subject_id"]): item
                for item in await _get_all(
                    api, f"users/{row.remote_user_id}/collections"
                )
            }
            local_rows = (
                await db.execute(
                    select(ActivityCollectionItem, ActivityCatalogItem)
                    .join(
                        ActivityCollection,
                        ActivityCollection.id == ActivityCollectionItem.collection_id,
                    )
                    .join(
                        ActivityCatalogItem,
                        ActivityCatalogItem.id.cast(String)
                        == ActivityCollectionItem.catalog_id,
                    )
                    .where(
                        ActivityCollection.account_id == account_id,
                        ActivityCollection.kind == "bangumi",
                        ActivityCatalogItem.provider == "bangumi",
                    )
                )
            ).all()
            local = {
                str(catalog.provider_key): (item, catalog)
                for item, catalog in local_rows
                if catalog.provider_key
            }
            for subject_id in sorted(set(remote) | set(local)):
                r, pair, base = (
                    remote.get(subject_id),
                    local.get(subject_id),
                    baseline.get(subject_id),
                )
                item = pair[0] if pair else None
                rv, lv = (
                    _remote_value(r) if r else None,
                    _local_value(item) if item else None,
                )
                try:
                    if r is None and base is not None and lv == base:
                        await db.delete(item)
                        counts["removed"] += 1
                        continue
                    if rv == lv:
                        counts["skipped"] += 1
                        next_state[subject_id] = rv
                        continue
                    conflict = (
                        rv != base and lv != base and rv is not None and lv is not None
                    )
                    counts["conflicts"] += int(conflict)
                    push = item is not None and (
                        r is None
                        or (lv != base and rv == base)
                        or (conflict and row.conflict_policy == "local")
                    )
                    if (
                        conflict
                        and row.conflict_policy == "latest"
                        and r is not None
                        and item is not None
                    ):
                        remote_at = datetime.datetime.fromisoformat(
                            r["updated_at"].replace("Z", "+00:00")
                        )
                        push = item.updated_at > remote_at
                    if push and lv is not None and pair is not None:
                        await _push(
                            api,
                            subject_id,
                            lv,
                            int(r["subject_type"])
                            if r
                            else next(
                                k for k, v in DOMAINS.items() if v == pair[1].domain
                            ),
                            private=bool(r.get("private", True)) if r else True,
                        )
                        counts["pushed"] += 1
                        next_state[subject_id] = lv
                    elif r is not None and rv is not None:
                        subject, domain = (
                            r["subject"],
                            DOMAINS.get(r["subject_type"], "custom"),
                        )
                        collection = await db.scalar(
                            select(ActivityCollection).where(
                                ActivityCollection.account_id == account_id,
                                ActivityCollection.kind == "bangumi",
                                ActivityCollection.domain == domain,
                            )
                        )
                        if collection is None:
                            collection = ActivityCollection(
                                account_id=account_id,
                                kind="bangumi",
                                domain=domain,
                                name=f"Bangumi {domain}",
                                is_public=False,
                            )
                            db.add(collection)
                            await db.flush()
                        if item is None:
                            await db.execute(
                                select(
                                    func.pg_advisory_xact_lock(
                                        func.hashtextextended(
                                            "bangumi-catalog:" + subject_id, 0
                                        )
                                    )
                                )
                            )
                            catalog = await db.scalar(
                                select(ActivityCatalogItem).where(
                                    ActivityCatalogItem.provider == "bangumi",
                                    ActivityCatalogItem.provider_key == subject_id,
                                )
                            )
                            if catalog is None:
                                catalog = ActivityCatalogItem(
                                    provider="bangumi",
                                    provider_key=subject_id,
                                    domain=domain,
                                    title=subject.get("name_cn")
                                    or subject.get("name", ""),
                                    artwork_url=(subject.get("images") or {}).get(
                                        "large"
                                    ),
                                )
                                db.add(catalog)
                                await db.flush()
                            item = ActivityCollectionItem(
                                collection_id=collection.id, catalog_id=str(catalog.id)
                            )
                            db.add(item)
                        item.status, item.rating, item.note = (
                            STATUS[rv["type"]],
                            rv["rate"],
                            rv["comment"],
                        )
                        item.progress, item.volume_progress = (
                            rv["ep_status"],
                            rv["vol_status"],
                        )
                        counts["pulled"] += 1
                        next_state[subject_id] = rv
                except (httpx.HTTPError, KeyError, ValueError, TypeError):
                    counts["failed"] += 1
                    if base is not None:
                        next_state[subject_id] = base
    except (httpx.HTTPError, InvalidToken, ValueError, KeyError, TypeError):
        row.last_error = "Bangumi sync failed; verify connection and retry"
        await db.commit()
        raise BizError(CommonErr.BAD_REQUEST, row.last_error) from None
    row.sync_state = next_state
    row.last_error = f"{counts['failed']} items failed" if counts["failed"] else None
    if not counts["failed"]:
        row.last_synced_at = now_iso()
    await db.flush()
    return counts
