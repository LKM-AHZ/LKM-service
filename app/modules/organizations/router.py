"""``/sphere/organizations`` 与 ``/sphere/posts/tags`` 兼容 REST 面（裸 JSON）。

desktop 直接以 Solar SDK 模型解析这些响应，故**不走统一 ApiResp 信封**：列表返回裸数组，
分页总数放 ``X-Total`` 响应头；错误仍由全局 BizError handler 收敛（HTTP 状态正确）。
"""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import CurrentUser
from app.db.session import get_read_session, get_session
from app.modules.organizations import service
from app.modules.organizations.models import Organization
from app.modules.organizations.schemas import (
    DomainCreate,
    FeatureToggle,
    HeatmapOut,
    InviteCreate,
    LeaderboardEntryOut,
    MemberOut,
    NotifyUpdate,
    OrganizationCreate,
    OrganizationOut,
    OrganizationUpdate,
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
from app.ports.authz import get_current_user

router = APIRouter(prefix="/sphere/organizations", tags=["organizations"])
tags_router = APIRouter(prefix="/sphere/posts/tags", tags=["organization-tags"])


def _base_url(request: Request) -> str:
    return str(request.base_url)


# ── 固定路径（须排在 /{identifier} 之前）────────────────────────────


@router.get("", response_model=list[OrganizationOut])
@router.get("/", response_model=list[OrganizationOut], include_in_schema=False)
async def list_managed(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[OrganizationOut]:
    return await service.list_managed(db, cur.id)


@router.post("", response_model=OrganizationOut)
async def create_organization(
    payload: OrganizationCreate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> OrganizationOut:
    return await service.create_organization(db, cur.id, payload)


@router.get("/quota", response_model=QuotaOut)
async def organization_quota(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> QuotaOut:
    return await service.organization_quota(db, cur.id)


@router.get("/invites", response_model=list[MemberOut])
async def list_invites(
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[MemberOut]:
    return await service.list_invites(db, cur.id, base_url=_base_url(request))


@router.post("/invites/{organization_name}")
async def invite_member(
    organization_name: str,
    payload: InviteCreate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    await service.invite_member(db, organization, cur.id, payload)
    return {"ok": True}


@router.post("/invites/{organization_name}/accept")
async def accept_invite(
    organization_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    await service.accept_invite(db, organization, cur.id)
    return {"ok": True}


@router.post("/invites/{organization_name}/decline")
async def decline_invite(
    organization_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    await service.decline_invite(db, organization, cur.id)
    return {"ok": True}


@router.get("/search", response_model=list[OrganizationOut])
async def search_organizations(
    query: str = Query(default=""),
    take: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_read_session),
) -> list[OrganizationOut]:
    if not query.strip():
        return []
    return await service.search_organizations(db, query, limit=take)


@router.get("/leaderboard", response_model=list[LeaderboardEntryOut])
async def organization_leaderboard(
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


@router.get("/of/{account_id}", response_model=list[OrganizationOut])
async def list_account_organizations(
    account_id: uuid.UUID,
    db: AsyncSession = Depends(get_read_session),
) -> list[OrganizationOut]:
    return await service.list_of_account(db, account_id)


# ── 发布者主体 ────────────────────────────────────────────────────────


@router.get("/{identifier}", response_model=OrganizationOut)
async def get_organization(
    identifier: str,
    db: AsyncSession = Depends(get_read_session),
) -> OrganizationOut:
    organization = await service.get_organization(db, identifier)
    return service.organization_out(organization)


@router.patch("/{organization_name}", response_model=OrganizationOut)
async def update_organization(
    organization_name: str,
    payload: OrganizationUpdate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> OrganizationOut:
    organization = await service.get_organization(db, organization_name)
    return await service.update_organization(db, organization, cur.id, payload)


@router.delete("/{organization_name}")
async def delete_organization(
    organization_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    await service.delete_organization(db, organization, cur.id)
    return {"ok": True}


# ── 成员 ──────────────────────────────────────────────────────────────


@router.get("/{organization_name}/members/me", response_model=MemberOut)
async def member_me(
    organization_name: str,
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> MemberOut:
    organization = await service.get_organization(db, organization_name)
    return await service.member_me(
        db, organization, cur.id, base_url=_base_url(request)
    )


@router.delete("/{organization_name}/members/me")
async def leave_organization(
    organization_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    await service.leave_organization(db, organization, cur.id)
    return {"ok": True}


@router.get("/{organization_name}/members", response_model=list[MemberOut])
async def list_members(
    organization_name: str,
    request: Request,
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[MemberOut]:
    organization = await service.get_organization(db, organization_name)
    items, total = await service.list_members(
        db,
        organization,
        cur.id,
        offset=offset,
        take=take,
        base_url=_base_url(request),
    )
    response.headers["X-Total"] = str(total)
    return items


@router.patch("/{organization_name}/members/{account_id}/role")
async def update_member_role(
    organization_name: str,
    account_id: uuid.UUID,
    role: int = Body(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    await service.update_member_role(db, organization, cur.id, account_id, role)
    return {"ok": True}


@router.delete("/{organization_name}/members/{account_id}")
async def remove_member(
    organization_name: str,
    account_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    await service.remove_member(db, organization, cur.id, account_id)
    return {"ok": True}


# ── 订阅者 ────────────────────────────────────────────────────────────


@router.get("/{organization_name}/subscribers", response_model=list[SubscriberOut])
async def list_subscribers(
    organization_name: str,
    request: Request,
    response: Response,
    offset: int = Query(default=0, ge=0),
    take: int = Query(default=20, ge=1, le=100),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[SubscriberOut]:
    organization = await service.get_organization(db, organization_name)
    items, total = await service.list_subscribers(
        db,
        organization,
        cur.id,
        offset=offset,
        take=take,
        base_url=_base_url(request),
    )
    response.headers["X-Total"] = str(total)
    return items


@router.post("/{organization_name}/subscribers/{account_id}")
async def add_subscriber(
    organization_name: str,
    account_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    await service.add_subscriber(db, organization, cur.id, account_id)
    return {"ok": True}


@router.delete("/{organization_name}/subscribers/{account_id}")
async def remove_subscriber(
    organization_name: str,
    account_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    await service.remove_subscriber(db, organization, cur.id, account_id)
    return {"ok": True}


# ── 功能开关 ──────────────────────────────────────────────────────────


@router.get("/{organization_name}/features", response_model=dict[str, bool])
async def organization_features(
    organization_name: str,
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    return await service.feature_map(db, organization)


@router.post("/{organization_name}/features")
async def enable_organization_feature(
    organization_name: str,
    payload: FeatureToggle,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    await service.set_feature(db, organization, cur.id, payload)
    return {"ok": True}


@router.delete("/{organization_name}/features")
async def disable_organization_feature(
    organization_name: str,
    flag: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    await service.unset_feature(db, organization, cur.id, flag)
    return {"ok": True}


# ── 统计 / 热度 / 评级 ────────────────────────────────────────────────


@router.get("/{organization_name}/stats", response_model=StatsOut)
async def organization_stats(
    organization_name: str,
    db: AsyncSession = Depends(get_read_session),
) -> StatsOut:
    organization = await service.get_organization(db, organization_name)
    return await service.stats(db, organization)


@router.get("/{organization_name}/heatmap", response_model=HeatmapOut)
async def organization_heatmap(
    organization_name: str,
    db: AsyncSession = Depends(get_read_session),
) -> HeatmapOut:
    organization = await service.get_organization(db, organization_name)
    return await service.heatmap(db, organization)


@router.get(
    "/{organization_name}/rating/overview", response_model=RatingOverviewOut
)
async def organization_rating_overview(
    organization_name: str,
    db: AsyncSession = Depends(get_read_session),
) -> RatingOverviewOut:
    organization = await service.get_organization(db, organization_name)
    return await service.rating_overview(db, organization)


# ── 验证域名 ──────────────────────────────────────────────────────────


@router.get(
    "/{organization_name}/domains", response_model=list[VerifiedDomainOut]
)
async def list_domains(
    organization_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[VerifiedDomainOut]:
    organization = await service.get_organization(db, organization_name)
    return await service.list_domains(db, organization, cur.id)


@router.post("/{organization_name}/domains", response_model=VerifiedDomainOut)
async def add_domain(
    organization_name: str,
    payload: DomainCreate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> VerifiedDomainOut:
    organization = await service.get_organization(db, organization_name)
    return await service.add_domain(db, organization, cur.id, payload.domain)


@router.delete("/{organization_name}/domains/{domain_id}")
async def delete_domain(
    organization_name: str,
    domain_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    await service.delete_domain(db, organization, cur.id, domain_id)
    return {"ok": True}


@router.post(
    "/{organization_name}/domains/{domain_id}/recheck",
    response_model=VerifiedDomainOut,
)
async def recheck_domain(
    organization_name: str,
    domain_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> VerifiedDomainOut:
    organization = await service.get_organization(db, organization_name)
    return await service.recheck_domain(db, organization, cur.id, domain_id)


# ── 订阅 ──────────────────────────────────────────────────────────────


@router.post(
    "/{organization_name}/subscribe", response_model=SubscriptionStatusOut
)
async def subscribe(
    organization_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> SubscriptionStatusOut:
    organization = await service.get_organization(db, organization_name)
    return await service.subscribe(db, organization, cur.id)


@router.post(
    "/{organization_name}/unsubscribe", response_model=SubscriptionStatusOut
)
async def unsubscribe(
    organization_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> SubscriptionStatusOut:
    organization = await service.get_organization(db, organization_name)
    return await service.unsubscribe(db, organization, cur.id)


@router.get(
    "/{organization_name}/subscription", response_model=SubscriptionStatusOut
)
async def subscription_status(
    organization_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> SubscriptionStatusOut:
    organization = await service.get_organization(db, organization_name)
    return await service.subscription_status(db, organization, cur.id)


@router.get("/{organization_name}/subscription/read-status")
async def get_read_status(
    organization_name: str,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> dict:
    organization = await service.get_organization(db, organization_name)
    return await service.get_read_status(db, organization, cur.id)


@router.put("/{organization_name}/subscription/read-status")
async def update_read_status(
    organization_name: str,
    last_read_at: datetime.datetime | None = Body(default=None, embed=True),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict:
    organization = await service.get_organization(db, organization_name)
    return await service.update_read_status(
        db, organization, cur.id, last_read_at
    )


@router.patch(
    "/{organization_name}/subscription/me/notify",
    response_model=SubscriptionOut,
)
async def update_subscription_notify(
    organization_name: str,
    payload: NotifyUpdate,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> SubscriptionOut:
    organization = await service.get_organization(db, organization_name)
    return await service.update_subscription_notify(
        db, organization, cur.id, payload.notify
    )


@router.get(
    "/{organization_name}/subscription/requests",
    response_model=list[SubscriptionOut],
)
async def list_follow_requests(
    organization_name: str,
    request: Request,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[SubscriptionOut]:
    organization = await service.get_organization(db, organization_name)
    return await service.follow_requests(
        db, organization, cur.id, base_url=_base_url(request)
    )


@router.post(
    "/{organization_name}/subscription/requests/{request_id}/approve"
)
async def approve_follow_request(
    organization_name: str,
    request_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    await service.review_follow_request(
        db, organization, cur.id, request_id, approve=True
    )
    return {"ok": True}


@router.post(
    "/{organization_name}/subscription/requests/{request_id}/reject"
)
async def reject_follow_request(
    organization_name: str,
    request_id: uuid.UUID,
    payload: RejectFollowRequest | None = Body(default=None),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    organization = await service.get_organization(db, organization_name)
    await service.review_follow_request(
        db,
        organization,
        cur.id,
        request_id,
        approve=False,
        reason=payload.reason if payload is not None else None,
    )
    return {"ok": True}


# ── 标签 ──────────────────────────────────────────────────────────────


async def _organization_for(db: AsyncSession, org: str) -> Organization:
    return await service.get_organization(db, org)


@tags_router.get("/quota", response_model=TagQuotaOut)
async def tag_quota(
    org: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> TagQuotaOut:
    organization = await _organization_for(db, org)
    return await service.tag_quota(db, organization, cur.id)


@tags_router.get("/{slug}", response_model=TagOut)
async def get_tag(
    slug: str,
    db: AsyncSession = Depends(get_read_session),
) -> TagOut:
    return await service.get_tag(db, slug)


@tags_router.post("", response_model=TagOut)
async def create_tag(
    payload: TagCreate,
    org: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> TagOut:
    organization = await _organization_for(db, org)
    return await service.create_tag(
        db, organization, cur.id, payload.slug, payload.name, payload.description
    )


@tags_router.patch("/{slug}", response_model=TagOut)
async def update_tag(
    slug: str,
    payload: TagUpdate,
    org: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> TagOut:
    organization = await _organization_for(db, org)
    return await service.update_tag(
        db, organization, cur.id, slug, payload.name, payload.description
    )


@tags_router.post("/{slug}/claim", response_model=TagOut)
async def claim_tag(
    slug: str,
    org: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> TagOut:
    organization = await _organization_for(db, org)
    return await service.claim_tag(db, organization, cur.id, slug)


@tags_router.post("/{slug}/release", response_model=TagOut)
async def release_tag(
    slug: str,
    org: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> TagOut:
    organization = await _organization_for(db, org)
    return await service.release_tag(db, organization, cur.id, slug)


@tags_router.patch("/{slug}/protect", response_model=TagOut)
async def set_tag_protection(
    slug: str,
    payload: TagProtectionUpdate,
    org: str = Query(...),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> TagOut:
    organization = await _organization_for(db, org)
    return await service.set_tag_protection(
        db, organization, cur.id, slug, payload.is_protected
    )
