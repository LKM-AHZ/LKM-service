"""``/sphere/publishers`` 与 ``/sphere/posts/tags`` 兼容 REST 面（裸 JSON）。

desktop 直接以 Solar SDK 模型解析这些响应，故**不走统一 ApiResp 信封**：列表返回裸数组，
分页总数放 ``X-Total`` 响应头；错误仍由全局 BizError handler 收敛（HTTP 状态正确）。
"""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.publisher import service
from app.modules.publisher.models import Publisher
from app.modules.publisher.schemas import (
    DomainCreate,
    FeatureToggle,
    HeatmapOut,
    IndividualPublisherCreate,
    InviteCreate,
    LeaderboardEntryOut,
    MemberOut,
    NotifyUpdate,
    PublisherOut,
    PublisherUpdate,
    QuotaOut,
    RatingOverviewOut,
    RejectFollowRequest,
    StatsOut,
    SubscriberOut,
    SubscriptionOut,
    SubscriptionStatusOut,
    SubscriptionWithStatusOut,
    TagCreate,
    TagOut,
    TagProtectionUpdate,
    TagQuotaOut,
    TagUpdate,
    VerifiedDomainOut,
)
from core.contracts import CurrentUser
from core.db.session import get_read_session, get_session
from core.ports.authz import get_current_user

router = APIRouter(prefix="/sphere/publishers", tags=["publisher"])
tags_router = APIRouter(prefix="/sphere/posts/tags", tags=["publisher-tags"])


def _base_url(request: Request) -> str:
    return str(request.base_url)


# ── 固定路径（须排在 /{identifier} 之前）────────────────────────────


@router.get("", response_model=list[PublisherOut])
@router.get("/", response_model=list[PublisherOut], include_in_schema=False)
async def list_managed(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[PublisherOut]:
    return await service.list_managed(db, cur.id)


@router.post("/individual", response_model=PublisherOut)
async def create_individual(
    payload: IndividualPublisherCreate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> PublisherOut:
    return await service.create_individual(db, cur.id, payload)


@router.get("/quota", response_model=QuotaOut)
async def publisher_quota(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> QuotaOut:
    return await service.publisher_quota(db, cur.id)


@router.get("/invites", response_model=list[MemberOut])
async def list_invites(
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[MemberOut]:
    return await service.list_invites(db, cur.id, base_url=_base_url(request))


@router.post("/invites/{publisher_name}")
async def invite_member(
    publisher_name: str,
    payload: InviteCreate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    await service.invite_member(db, publisher, cur.id, payload)
    return {"ok": True}


@router.post("/invites/{publisher_name}/accept")
async def accept_invite(
    publisher_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    await service.accept_invite(db, publisher, cur.id)
    return {"ok": True}


@router.post("/invites/{publisher_name}/decline")
async def decline_invite(
    publisher_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    await service.decline_invite(db, publisher, cur.id)
    return {"ok": True}


@router.get("/search", response_model=list[PublisherOut])
async def search_publishers(
    query: str = Query(default=""),
    take: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_read_session),
) -> list[PublisherOut]:
    if not query.strip():
        return []
    return await service.search_publishers(db, query, limit=take)


@router.get("/leaderboard", response_model=list[LeaderboardEntryOut])
async def publisher_leaderboard(
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_read_session),
) -> list[LeaderboardEntryOut]:
    items, total = await service.leaderboard(db, offset=offset, take=take)
    response.headers["X-Total"] = str(total)
    return items


@router.get("/subscriptions", response_model=list[SubscriptionWithStatusOut])
async def my_subscriptions(
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    order: str | None = Query(default=None),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[SubscriptionWithStatusOut]:
    items, total = await service.my_subscriptions(
        db, cur.id, offset=offset, take=take, order=order
    )
    response.headers["X-Total"] = str(total)
    return items


@router.put("/subscriptions/read-status")
async def mark_all_read(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict:
    return await service.mark_all_read(db, cur.id)


@router.get("/of/{account_id}", response_model=list[PublisherOut])
async def list_account_publishers(
    account_id: uuid.UUID,
    db: AsyncSession = Depends(get_read_session),
) -> list[PublisherOut]:
    return await service.list_of_account(db, account_id)


# ── 发布者主体 ────────────────────────────────────────────────────────


@router.get("/{identifier}", response_model=PublisherOut)
async def get_publisher(
    identifier: str,
    db: AsyncSession = Depends(get_read_session),
) -> PublisherOut:
    publisher = await service.get_publisher(db, identifier)
    return service.publisher_out(publisher)


@router.patch("/{publisher_name}", response_model=PublisherOut)
async def update_publisher(
    publisher_name: str,
    payload: PublisherUpdate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> PublisherOut:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.update_publisher(db, publisher, cur.id, payload)


@router.delete("/{publisher_name}")
async def delete_publisher(
    publisher_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    await service.delete_publisher(db, publisher, cur.id)
    return {"ok": True}


# ── 成员 ──────────────────────────────────────────────────────────────


@router.get("/{publisher_name}/members/me", response_model=MemberOut)
async def member_me(
    publisher_name: str,
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> MemberOut:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.member_me(
        db, publisher, cur.id, base_url=_base_url(request)
    )


@router.delete("/{publisher_name}/members/me")
async def leave_publisher(
    publisher_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    await service.leave_publisher(db, publisher, cur.id)
    return {"ok": True}


@router.get("/{publisher_name}/members", response_model=list[MemberOut])
async def list_members(
    publisher_name: str,
    request: Request,
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[MemberOut]:
    publisher = await service.get_publisher(db, publisher_name)
    items, total = await service.list_members(
        db,
        publisher,
        cur.id,
        offset=offset,
        take=take,
        base_url=_base_url(request),
    )
    response.headers["X-Total"] = str(total)
    return items


@router.patch("/{publisher_name}/members/{account_id}/role")
async def update_member_role(
    publisher_name: str,
    account_id: uuid.UUID,
    role: int = Body(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    await service.update_member_role(db, publisher, cur.id, account_id, role)
    return {"ok": True}


@router.delete("/{publisher_name}/members/{account_id}")
async def remove_member(
    publisher_name: str,
    account_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    await service.remove_member(db, publisher, cur.id, account_id)
    return {"ok": True}


# ── 订阅者 ────────────────────────────────────────────────────────────


@router.get("/{publisher_name}/subscribers", response_model=list[SubscriberOut])
async def list_subscribers(
    publisher_name: str,
    request: Request,
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[SubscriberOut]:
    publisher = await service.get_publisher(db, publisher_name)
    items, total = await service.list_subscribers(
        db,
        publisher,
        cur.id,
        offset=offset,
        take=take,
        base_url=_base_url(request),
    )
    response.headers["X-Total"] = str(total)
    return items


@router.post("/{publisher_name}/subscribers/{account_id}")
async def add_subscriber(
    publisher_name: str,
    account_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    await service.add_subscriber(db, publisher, cur.id, account_id)
    return {"ok": True}


@router.delete("/{publisher_name}/subscribers/{account_id}")
async def remove_subscriber(
    publisher_name: str,
    account_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    await service.remove_subscriber(db, publisher, cur.id, account_id)
    return {"ok": True}


# ── 功能开关 ──────────────────────────────────────────────────────────


@router.get("/{publisher_name}/features", response_model=dict[str, bool])
async def publisher_features(
    publisher_name: str,
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.feature_map(db, publisher)


@router.post("/{publisher_name}/features")
async def enable_publisher_feature(
    publisher_name: str,
    payload: FeatureToggle,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    await service.set_feature(db, publisher, cur.id, payload)
    return {"ok": True}


@router.delete("/{publisher_name}/features")
async def disable_publisher_feature(
    publisher_name: str,
    flag: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    await service.unset_feature(db, publisher, cur.id, flag)
    return {"ok": True}


# ── 统计 / 热度 / 评级 ────────────────────────────────────────────────


@router.get("/{publisher_name}/stats", response_model=StatsOut)
async def publisher_stats(
    publisher_name: str,
    db: AsyncSession = Depends(get_read_session),
) -> StatsOut:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.stats(db, publisher)


@router.get("/{publisher_name}/heatmap", response_model=HeatmapOut)
async def publisher_heatmap(
    publisher_name: str,
    db: AsyncSession = Depends(get_read_session),
) -> HeatmapOut:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.heatmap(db, publisher)


@router.get(
    "/{publisher_name}/rating/overview", response_model=RatingOverviewOut
)
async def publisher_rating_overview(
    publisher_name: str,
    db: AsyncSession = Depends(get_read_session),
) -> RatingOverviewOut:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.rating_overview(db, publisher)


# ── 验证域名 ──────────────────────────────────────────────────────────


@router.get(
    "/{publisher_name}/domains", response_model=list[VerifiedDomainOut]
)
async def list_domains(
    publisher_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[VerifiedDomainOut]:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.list_domains(db, publisher, cur.id)


@router.post("/{publisher_name}/domains", response_model=VerifiedDomainOut)
async def add_domain(
    publisher_name: str,
    payload: DomainCreate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> VerifiedDomainOut:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.add_domain(db, publisher, cur.id, payload.domain)


@router.delete("/{publisher_name}/domains/{domain_id}")
async def delete_domain(
    publisher_name: str,
    domain_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    await service.delete_domain(db, publisher, cur.id, domain_id)
    return {"ok": True}


@router.post(
    "/{publisher_name}/domains/{domain_id}/recheck",
    response_model=VerifiedDomainOut,
)
async def recheck_domain(
    publisher_name: str,
    domain_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> VerifiedDomainOut:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.recheck_domain(db, publisher, cur.id, domain_id)


# ── 订阅 ──────────────────────────────────────────────────────────────


@router.post(
    "/{publisher_name}/subscribe", response_model=SubscriptionStatusOut
)
async def subscribe(
    publisher_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> SubscriptionStatusOut:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.subscribe(db, publisher, cur.id)


@router.post(
    "/{publisher_name}/unsubscribe", response_model=SubscriptionStatusOut
)
async def unsubscribe(
    publisher_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> SubscriptionStatusOut:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.unsubscribe(db, publisher, cur.id)


@router.get(
    "/{publisher_name}/subscription", response_model=SubscriptionStatusOut
)
async def subscription_status(
    publisher_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> SubscriptionStatusOut:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.subscription_status(db, publisher, cur.id)


@router.get("/{publisher_name}/subscription/read-status")
async def get_read_status(
    publisher_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.get_read_status(db, publisher, cur.id)


@router.put("/{publisher_name}/subscription/read-status")
async def update_read_status(
    publisher_name: str,
    last_read_at: datetime.datetime | None = Body(default=None, embed=True),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.update_read_status(
        db, publisher, cur.id, last_read_at
    )


@router.patch(
    "/{publisher_name}/subscription/me/notify",
    response_model=SubscriptionOut,
)
async def update_subscription_notify(
    publisher_name: str,
    payload: NotifyUpdate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> SubscriptionOut:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.update_subscription_notify(
        db, publisher, cur.id, payload.notify
    )


@router.get(
    "/{publisher_name}/subscription/requests",
    response_model=list[SubscriptionOut],
)
async def list_follow_requests(
    publisher_name: str,
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[SubscriptionOut]:
    publisher = await service.get_publisher(db, publisher_name)
    return await service.follow_requests(
        db, publisher, cur.id, base_url=_base_url(request)
    )


@router.post(
    "/{publisher_name}/subscription/requests/{request_id}/approve"
)
async def approve_follow_request(
    publisher_name: str,
    request_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    await service.review_follow_request(
        db, publisher, cur.id, request_id, approve=True
    )
    return {"ok": True}


@router.post(
    "/{publisher_name}/subscription/requests/{request_id}/reject"
)
async def reject_follow_request(
    publisher_name: str,
    request_id: uuid.UUID,
    payload: RejectFollowRequest | None = Body(default=None),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    publisher = await service.get_publisher(db, publisher_name)
    await service.review_follow_request(
        db,
        publisher,
        cur.id,
        request_id,
        approve=False,
        reason=payload.reason if payload is not None else None,
    )
    return {"ok": True}


# ── 标签 ──────────────────────────────────────────────────────────────


async def _publisher_for(db: AsyncSession, pub: str) -> Publisher:
    return await service.get_publisher(db, pub)


@tags_router.get("/quota", response_model=TagQuotaOut)
async def tag_quota(
    pub: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> TagQuotaOut:
    publisher = await _publisher_for(db, pub)
    return await service.tag_quota(db, publisher, cur.id)


@tags_router.get("/{slug}", response_model=TagOut)
async def get_tag(
    slug: str,
    db: AsyncSession = Depends(get_read_session),
) -> TagOut:
    return await service.get_tag(db, slug)


@tags_router.post("", response_model=TagOut)
async def create_tag(
    payload: TagCreate,
    pub: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> TagOut:
    publisher = await _publisher_for(db, pub)
    return await service.create_tag(
        db, publisher, cur.id, payload.slug, payload.name, payload.description
    )


@tags_router.patch("/{slug}", response_model=TagOut)
async def update_tag(
    slug: str,
    payload: TagUpdate,
    pub: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> TagOut:
    publisher = await _publisher_for(db, pub)
    return await service.update_tag(
        db, publisher, cur.id, slug, payload.name, payload.description
    )


@tags_router.post("/{slug}/claim", response_model=TagOut)
async def claim_tag(
    slug: str,
    pub: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> TagOut:
    publisher = await _publisher_for(db, pub)
    return await service.claim_tag(db, publisher, cur.id, slug)


@tags_router.post("/{slug}/release", response_model=TagOut)
async def release_tag(
    slug: str,
    pub: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> TagOut:
    publisher = await _publisher_for(db, pub)
    return await service.release_tag(db, publisher, cur.id, slug)


@tags_router.patch("/{slug}/protect", response_model=TagOut)
async def set_tag_protection(
    slug: str,
    payload: TagProtectionUpdate,
    pub: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> TagOut:
    publisher = await _publisher_for(db, pub)
    return await service.set_tag_protection(
        db, publisher, cur.id, slug, payload.is_protected
    )
