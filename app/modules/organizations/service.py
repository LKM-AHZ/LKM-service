"""组织域业务实现：组织/成员/邀请/订阅/功能开关/域名/标签/统计。

统计口径（创作者中心）：
- ``posts_created``：该组织**成员账号**已发布、未软删的内容条目数；
- ``upvote_received``：这些内容的 ``like_count`` 之和；
- ``downvote_received``：成员账号名下帖子的点踩表情（``PostReaction.attitude == 2``）数；
- 评级分数 = 收到的点赞总数，排名按分数降序，百分位为 ``(N-rank+1)/N``。
"""

from __future__ import annotations

import datetime
import re
import uuid

import httpx
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.contracts import UserSnapshot
from app.db.base import now_iso
from app.err import BizError, CommonErr
from app.modules.organizations.models import (
    ROLE_MANAGER,
    ROLE_MEMBER,
    ROLE_OWNER,
    SUB_ACCEPTED,
    SUB_PENDING,
    SUB_REJECTED,
    Organization,
    OrganizationFeature,
    OrganizationMember,
    OrganizationSubscription,
    OrganizationVerifiedDomain,
    PostTag,
)
from app.modules.organizations.schemas import (
    AccountOut,
    AccountProfileOut,
    FeatureToggle,
    FileRefOut,
    HeatmapItemOut,
    HeatmapOut,
    InviteCreate,
    LeaderboardEntryOut,
    MemberOut,
    OrganizationCreate,
    OrganizationOut,
    OrganizationUpdate,
    QuotaOut,
    RatingOverviewOut,
    StatsOut,
    SubscriberOut,
    SubscriptionOut,
    SubscriptionStatusOut,
    SubscriptionWithStatusOut,
    TagOut,
    TagQuotaOut,
    TagRecordOut,
    VerifiedDomainOut,
)
from app.ports import content as content_port
from app.ports.accounts import account_data
from app.ports.snapshot import get_user_snapshot, get_user_snapshot_batch

#: 已知组织开关（与 desktop 的 ``publisherFeatureFlags`` 一致）。
KNOWN_FEATURE_FLAGS = frozenset({"followRequiresApproval", "postsRequireFollow"})

#: 组织槽位与受保护标签配额（产品参数，经 Settings 配置）。
PUBLISHER_SLOT_TOTAL = settings.organization_slot_total
PROTECTED_TAG_TOTAL = settings.organization_protected_tag_total

#: 域名验证文件路径与提示文案里的位置一致。
DOMAIN_VERIFICATION_PATH = "/.well-known/dyson-domains.txt"

_HANDLE_RE = re.compile(r"^[a-zA-Z0-9_]{2,32}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,99}$")
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+"
    r"[a-zA-Z]{2,63}$"
)


def _parse_uuid(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(value)
    except (ValueError, TypeError):
        return None


def _file_ref(file_id: uuid.UUID | None) -> FileRefOut | None:
    """组织图标/封面：按约定是图片。

    SDK 依 ``mime_type`` 分派渲染；只回 id 会让桌面把封面当成通用文件。
    ``url`` 留空，桌面按 id 走 LKM 文件预览。
    """
    if file_id is None:
        return None
    return FileRefOut(id=str(file_id), mime_type="image/*")


def _account_out(
    snapshot: UserSnapshot | None,
    user_id: uuid.UUID,
    *,
    timestamp: datetime.datetime,
    base_url: str,
) -> AccountOut:
    """复用 ``/stargate`` 好友兼容面的最小 SnAccount 形状。"""
    name = snapshot.username if snapshot is not None else str(user_id)
    nick = name
    picture = None
    if snapshot is not None:
        nick = snapshot.nickname or snapshot.display_name or name
        if snapshot.avatar:
            picture = {
                "id": snapshot.avatar,
                "name": "avatar",
                "mime_type": "image/*",
                "url": (f"{base_url}api/v1/auth/avatar/{user_id}?v={snapshot.avatar}"),
            }
    profile = AccountProfileOut(
        id=str(user_id),
        bio=snapshot.bio if snapshot is not None else "",
        active_badge=snapshot.active_badge if snapshot is not None else None,
        picture=picture,
        created_at=timestamp,
        updated_at=timestamp,
    )
    return AccountOut(
        id=str(user_id),
        name=name,
        nick=nick,
        is_superuser=snapshot is not None and snapshot.role == "admin",
        profile=profile,
        created_at=timestamp,
        updated_at=timestamp,
    )


def organization_out(
    organization: Organization, *, account: AccountOut | None = None
) -> OrganizationOut:
    return OrganizationOut(
        id=str(organization.id),
        type=1,
        name=organization.name,
        nick=organization.nick,
        bio=organization.bio,
        picture=_file_ref(organization.picture_id),
        background=_file_ref(organization.background_id),
        account_id=account.id if account is not None else None,
        account=account,
        created_at=organization.created_at,
        updated_at=organization.updated_at,
        deleted_at=organization.deleted_at,
    )


def _subscription_out(
    row: OrganizationSubscription,
    *,
    organization: Organization | None = None,
    account: AccountOut | None = None,
) -> SubscriptionOut:
    pending = row.state == SUB_PENDING
    return SubscriptionOut(
        id=str(row.id),
        account_id=str(row.account_id),
        publisher_id=str(row.organization_id),
        publisher=organization_out(organization) if organization is not None else None,
        state=row.state,
        notify=row.notify,
        last_read_at=row.last_read_at,
        reviewed_at=row.reviewed_at,
        reviewed_by_account_id=(
            str(row.reviewed_by_account_id)
            if row.reviewed_by_account_id is not None
            else None
        ),
        reject_reason=row.reject_reason,
        ended_at=row.ended_at,
        is_pending=pending,
        is_active=row.state == SUB_ACCEPTED and row.ended_at is None,
        account=account,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _status_out(
    row: OrganizationSubscription | None, *, requires_approval: bool
) -> SubscriptionStatusOut:
    if row is None:
        return SubscriptionStatusOut(requires_approval=requires_approval)
    status = (
        "pending"
        if row.state == SUB_PENDING
        else ("active" if row.state == SUB_ACCEPTED else "rejected")
    )
    sub = _subscription_out(row)
    return SubscriptionStatusOut(
        subscription=sub,
        follow_request=sub if row.state == SUB_PENDING else None,
        requires_approval=requires_approval,
        status=status,
        is_pending=row.state == SUB_PENDING,
        is_active=row.state == SUB_ACCEPTED,
        notify=row.notify,
    )


# ── 组织 ────────────────────────────────────────────────────────────


async def get_organization(db: AsyncSession, identifier: str) -> Organization:
    organization = await db.scalar(
        select(Organization).where(
            Organization.name == identifier, Organization.deleted_at.is_(None)
        )
    )
    if organization is None:
        pk = _parse_uuid(identifier)
        if pk is not None:
            organization = await db.scalar(
                select(Organization).where(
                    Organization.id == pk, Organization.deleted_at.is_(None)
                )
            )
    if organization is None:
        raise BizError(CommonErr.NOT_FOUND, "组织不存在")
    return organization


async def get_membership(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    account_id: uuid.UUID,
    active_only: bool = True,
) -> OrganizationMember | None:
    stmt = select(OrganizationMember).where(
        OrganizationMember.organization_id == organization_id,
        OrganizationMember.account_id == account_id,
    )
    if active_only:
        stmt = stmt.where(OrganizationMember.joined_at.is_not(None))
    return await db.scalar(stmt)


async def require_role(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    min_role: int,
) -> OrganizationMember:
    row = await get_membership(
        db, organization_id=organization.id, account_id=account_id
    )
    if row is None or row.role < min_role:
        raise BizError(CommonErr.FORBIDDEN, "没有该组织的权限")
    return row


async def list_managed(
    db: AsyncSession, account_id: uuid.UUID
) -> list[OrganizationOut]:
    rows = (
        await db.execute(
            select(Organization)
            .join(
                OrganizationMember,
                OrganizationMember.organization_id == Organization.id,
            )
            .where(
                OrganizationMember.account_id == account_id,
                OrganizationMember.joined_at.is_not(None),
                Organization.deleted_at.is_(None),
            )
            .order_by(Organization.created_at, Organization.id)
        )
    ).scalars()
    return [organization_out(p) for p in rows]


async def list_of_account(
    db: AsyncSession, account_id: uuid.UUID
) -> list[OrganizationOut]:
    return await list_managed(db, account_id)


async def create_organization(
    db: AsyncSession, account_id: uuid.UUID, payload: OrganizationCreate
) -> OrganizationOut:
    name = payload.name.strip().lower()
    if not _HANDLE_RE.fullmatch(name):
        raise BizError(
            CommonErr.INVALID_INPUT, "组织名只允许 2-32 位字母、数字或下划线"
        )
    exists = await db.scalar(select(Organization.id).where(Organization.name == name))
    if exists is not None:
        raise BizError(CommonErr.CONFLICT, "该组织名已被占用")

    owned = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(OrganizationMember)
                .join(
                    Organization, Organization.id == OrganizationMember.organization_id
                )
                .where(
                    OrganizationMember.account_id == account_id,
                    OrganizationMember.role == ROLE_OWNER,
                    OrganizationMember.joined_at.is_not(None),
                    Organization.deleted_at.is_(None),
                )
            )
        )
        or 0
    )
    if owned >= PUBLISHER_SLOT_TOTAL:
        raise BizError(CommonErr.CONFLICT, "组织槽位已用完")

    organization = Organization(
        name=name,
        nick=payload.nick.strip() or name,
        bio=payload.bio,
        picture_id=_parse_uuid(payload.picture_id),
        background_id=_parse_uuid(payload.background_id),
    )
    db.add(organization)
    try:
        await db.flush()
        db.add(
            OrganizationMember(
                organization_id=organization.id,
                account_id=account_id,
                role=ROLE_OWNER,
                joined_at=now_iso(),
            )
        )
        await db.flush()
    except IntegrityError as exc:
        raise BizError(CommonErr.CONFLICT, "该组织名已被占用") from exc
    await db.refresh(organization)
    return organization_out(organization)


async def update_organization(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    payload: OrganizationUpdate,
) -> OrganizationOut:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    fields = payload.model_fields_set
    if "nick" in fields and payload.nick is not None:
        organization.nick = payload.nick.strip() or organization.name
    if "bio" in fields and payload.bio is not None:
        organization.bio = payload.bio
    if "picture_id" in fields:
        organization.picture_id = _parse_uuid(payload.picture_id)
    if "background_id" in fields:
        organization.background_id = _parse_uuid(payload.background_id)
    await db.flush()
    await db.refresh(organization)
    return organization_out(organization)


async def delete_organization(
    db: AsyncSession, organization: Organization, account_id: uuid.UUID
) -> None:
    await require_role(db, organization, account_id, ROLE_OWNER)
    organization.deleted_at = now_iso()
    await db.flush()


async def organization_quota(db: AsyncSession, account_id: uuid.UUID) -> QuotaOut:
    rows = (
        await db.execute(
            select(Organization)
            .join(
                OrganizationMember,
                OrganizationMember.organization_id == Organization.id,
            )
            .where(
                OrganizationMember.account_id == account_id,
                OrganizationMember.joined_at.is_not(None),
                OrganizationMember.role == ROLE_OWNER,
                Organization.deleted_at.is_(None),
            )
        )
    ).scalars()
    owned = list(rows)
    used = len(owned)
    return QuotaOut(
        total=PUBLISHER_SLOT_TOTAL,
        used=used,
        remaining=max(PUBLISHER_SLOT_TOTAL - used, 0),
        records=[
            {"organization_id": str(p.id), "name": p.name, "nick": p.nick}
            for p in owned
        ],
    )


# ── 成员 / 邀请 ───────────────────────────────────────────────────────


@account_data
async def _member_outs(
    db: AsyncSession,
    rows: list[OrganizationMember],
    *,
    organization: Organization | None,
    base_url: str,
) -> list[MemberOut]:
    account_ids = [row.account_id for row in rows]
    snapshots = (
        await get_user_snapshot_batch(db, user_ids=account_ids) if account_ids else {}
    )
    out: list[MemberOut] = []
    for row in rows:
        account = _account_out(
            snapshots.get(row.account_id),
            row.account_id,
            timestamp=row.updated_at,
            base_url=base_url,
        )
        out.append(
            MemberOut(
                publisher_id=str(row.organization_id),
                publisher=(
                    organization_out(organization) if organization is not None else None
                ),
                account_id=str(row.account_id),
                account=account,
                role=row.role,
                joined_at=row.joined_at,
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
        )
    return out


async def member_me(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    *,
    base_url: str,
) -> MemberOut:
    row = await get_membership(
        db, organization_id=organization.id, account_id=account_id
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "不是该组织的成员")
    [out] = await _member_outs(db, [row], organization=organization, base_url=base_url)
    return out


async def list_members(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    *,
    offset: int,
    take: int,
    base_url: str,
) -> tuple[list[MemberOut], int]:
    requester = await require_role(db, organization, account_id, ROLE_MEMBER)
    stmt = select(OrganizationMember).where(
        OrganizationMember.organization_id == organization.id
    )
    if requester.role < ROLE_MANAGER:
        stmt = stmt.where(OrganizationMember.joined_at.is_not(None))
    total = int(
        (await db.scalar(select(func.count()).select_from(stmt.subquery()))) or 0
    )
    rows = list(
        (
            await db.execute(
                stmt.order_by(OrganizationMember.created_at, OrganizationMember.id)
                .offset(offset)
                .limit(take)
            )
        ).scalars()
    )
    return (
        await _member_outs(db, rows, organization=organization, base_url=base_url),
        total,
    )


async def invite_member(
    db: AsyncSession,
    organization: Organization,
    requester_id: uuid.UUID,
    payload: InviteCreate,
) -> None:
    await require_role(db, organization, requester_id, ROLE_MANAGER)
    target = _parse_uuid(payload.related_user_id)
    if target is None:
        raise BizError(CommonErr.INVALID_INPUT, "无效的用户 ID")
    if await get_user_snapshot(db, user_id=target) is None:
        raise BizError(CommonErr.NOT_FOUND, "目标用户不存在")
    if payload.role < ROLE_MEMBER or payload.role >= ROLE_OWNER:
        raise BizError(CommonErr.INVALID_INPUT, "邀请角色必须为 0 或 50")
    existing = await get_membership(
        db, organization_id=organization.id, account_id=target, active_only=False
    )
    if existing is not None:
        raise BizError(CommonErr.CONFLICT, "该用户已是成员或有待处理邀请")
    db.add(
        OrganizationMember(
            organization_id=organization.id,
            account_id=target,
            role=payload.role,
            joined_at=None,
            invited_by=requester_id,
        )
    )
    await db.flush()


@account_data
async def list_invites(
    db: AsyncSession, account_id: uuid.UUID, *, base_url: str
) -> list[MemberOut]:
    rows = list(
        (
            await db.execute(
                select(OrganizationMember)
                .join(
                    Organization, Organization.id == OrganizationMember.organization_id
                )
                .where(
                    OrganizationMember.account_id == account_id,
                    OrganizationMember.joined_at.is_(None),
                    Organization.deleted_at.is_(None),
                )
                .order_by(OrganizationMember.created_at, OrganizationMember.id)
            )
        ).scalars()
    )
    organization_ids = {row.organization_id for row in rows}
    organizations = (
        {
            p.id: p
            for p in (
                await db.execute(
                    select(Organization).where(Organization.id.in_(organization_ids))
                )
            ).scalars()
        }
        if organization_ids
        else {}
    )
    snapshots = await get_user_snapshot_batch(db, user_ids=[account_id])
    account = _account_out(
        snapshots.get(account_id),
        account_id,
        timestamp=now_iso(),
        base_url=base_url,
    )
    return [
        MemberOut(
            publisher_id=str(row.organization_id),
            publisher=(
                organization_out(organizations[row.organization_id])
                if row.organization_id in organizations
                else None
            ),
            account_id=str(row.account_id),
            account=account,
            role=row.role,
            joined_at=None,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row in rows
    ]


async def accept_invite(
    db: AsyncSession, organization: Organization, account_id: uuid.UUID
) -> None:
    row = await get_membership(
        db, organization_id=organization.id, account_id=account_id, active_only=False
    )
    if row is None or row.joined_at is not None:
        raise BizError(CommonErr.NOT_FOUND, "没有待接受的邀请")
    row.joined_at = now_iso()
    await db.flush()


async def decline_invite(
    db: AsyncSession, organization: Organization, account_id: uuid.UUID
) -> None:
    row = await get_membership(
        db, organization_id=organization.id, account_id=account_id, active_only=False
    )
    if row is None or row.joined_at is not None:
        raise BizError(CommonErr.NOT_FOUND, "没有待接受的邀请")
    await db.delete(row)
    await db.flush()


async def update_member_role(
    db: AsyncSession,
    organization: Organization,
    requester_id: uuid.UUID,
    target_id: uuid.UUID,
    new_role: int,
) -> None:
    requester = await require_role(db, organization, requester_id, ROLE_MANAGER)
    if new_role < ROLE_MEMBER or new_role > ROLE_OWNER:
        raise BizError(CommonErr.INVALID_INPUT, "角色必须在 0 到 100 之间")
    target = await get_membership(
        db, organization_id=organization.id, account_id=target_id
    )
    if target is None:
        raise BizError(CommonErr.NOT_FOUND, "成员不存在")
    if requester.role < ROLE_OWNER and (
        target.role >= ROLE_MANAGER or new_role >= ROLE_MANAGER
    ):
        raise BizError(CommonErr.FORBIDDEN, "只有所有者可以调整管理者角色")
    if new_role == ROLE_OWNER and requester.role < ROLE_OWNER:
        raise BizError(CommonErr.FORBIDDEN, "只有所有者可以转让所有权")
    if new_role == ROLE_OWNER and target.id != requester.id:
        owners = (
            await db.execute(
                select(OrganizationMember).where(
                    OrganizationMember.organization_id == organization.id,
                    OrganizationMember.role == ROLE_OWNER,
                    OrganizationMember.id != target.id,
                )
            )
        ).scalars()
        for owner in owners:
            owner.role = ROLE_MANAGER
    target.role = new_role
    await db.flush()


async def remove_member(
    db: AsyncSession,
    organization: Organization,
    requester_id: uuid.UUID,
    target_id: uuid.UUID,
) -> None:
    requester = await require_role(db, organization, requester_id, ROLE_MANAGER)
    target = await get_membership(
        db, organization_id=organization.id, account_id=target_id
    )
    if target is None:
        raise BizError(CommonErr.NOT_FOUND, "成员不存在")
    if target.role == ROLE_OWNER:
        raise BizError(CommonErr.BAD_REQUEST, "不能移除所有者，请先转让所有权")
    if requester.role < ROLE_OWNER and target.role >= ROLE_MANAGER:
        raise BizError(CommonErr.FORBIDDEN, "只有所有者可以移除管理者")
    await db.delete(target)
    await db.flush()


async def leave_organization(
    db: AsyncSession, organization: Organization, account_id: uuid.UUID
) -> None:
    row = await get_membership(
        db, organization_id=organization.id, account_id=account_id, active_only=False
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "不是该组织的成员")
    if row.role == ROLE_OWNER:
        raise BizError(CommonErr.BAD_REQUEST, "所有者不能退出，请先转让所有权")
    await db.delete(row)
    await db.flush()


# ── 功能开关 ──────────────────────────────────────────────────────────


async def feature_map(db: AsyncSession, organization: Organization) -> dict[str, bool]:
    rows = (
        await db.execute(
            select(OrganizationFeature.flag).where(
                OrganizationFeature.organization_id == organization.id
            )
        )
    ).scalars()
    enabled = set(rows)
    return {flag: flag in enabled for flag in sorted(KNOWN_FEATURE_FLAGS)}


async def is_gatekept(db: AsyncSession, organization: Organization) -> bool:
    row = await db.scalar(
        select(OrganizationFeature.flag).where(
            OrganizationFeature.organization_id == organization.id,
            OrganizationFeature.flag == "followRequiresApproval",
        )
    )
    return row is not None


async def set_feature(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    payload: FeatureToggle,
) -> None:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    if payload.flag not in KNOWN_FEATURE_FLAGS:
        raise BizError(CommonErr.INVALID_INPUT, "未知的功能开关")
    existing = await db.scalar(
        select(OrganizationFeature).where(
            OrganizationFeature.organization_id == organization.id,
            OrganizationFeature.flag == payload.flag,
        )
    )
    if existing is None:
        db.add(OrganizationFeature(organization_id=organization.id, flag=payload.flag))
        await db.flush()


async def unset_feature(
    db: AsyncSession, organization: Organization, account_id: uuid.UUID, flag: str
) -> None:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    if flag not in KNOWN_FEATURE_FLAGS:
        raise BizError(CommonErr.INVALID_INPUT, "未知的功能开关")
    await db.execute(
        delete(OrganizationFeature).where(
            OrganizationFeature.organization_id == organization.id,
            OrganizationFeature.flag == flag,
        )
    )
    await db.flush()


# ── 订阅 ──────────────────────────────────────────────────────────────


async def _get_subscription(
    db: AsyncSession, organization_id: uuid.UUID, account_id: uuid.UUID
) -> OrganizationSubscription | None:
    return await db.scalar(
        select(OrganizationSubscription).where(
            OrganizationSubscription.organization_id == organization_id,
            OrganizationSubscription.account_id == account_id,
        )
    )


async def subscribe(
    db: AsyncSession, organization: Organization, account_id: uuid.UUID
) -> SubscriptionStatusOut:
    requires_approval = await is_gatekept(db, organization)
    row = await _get_subscription(db, organization.id, account_id)
    state = SUB_PENDING if requires_approval else SUB_ACCEPTED
    if row is None:
        row = OrganizationSubscription(
            organization_id=organization.id,
            account_id=account_id,
            state=state,
            notify=True,
        )
        db.add(row)
    else:
        row.state = state
        row.ended_at = None
        row.reject_reason = None
        row.reviewed_at = None
        row.reviewed_by_account_id = None
    await db.flush()
    await db.refresh(row)
    return _status_out(row, requires_approval=requires_approval)


async def unsubscribe(
    db: AsyncSession, organization: Organization, account_id: uuid.UUID
) -> SubscriptionStatusOut:
    row = await _get_subscription(db, organization.id, account_id)
    if row is not None:
        await db.delete(row)
        await db.flush()
    return _status_out(None, requires_approval=await is_gatekept(db, organization))


async def subscription_status(
    db: AsyncSession, organization: Organization, account_id: uuid.UUID
) -> SubscriptionStatusOut:
    row = await _get_subscription(db, organization.id, account_id)
    return _status_out(row, requires_approval=await is_gatekept(db, organization))


@account_data
async def follow_requests(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    *,
    base_url: str,
) -> list[SubscriptionOut]:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    rows = list(
        (
            await db.execute(
                select(OrganizationSubscription)
                .where(
                    OrganizationSubscription.organization_id == organization.id,
                    OrganizationSubscription.state == SUB_PENDING,
                )
                .order_by(
                    OrganizationSubscription.created_at,
                    OrganizationSubscription.id,
                )
            )
        ).scalars()
    )
    snapshots = (
        await get_user_snapshot_batch(db, user_ids=[row.account_id for row in rows])
        if rows
        else {}
    )
    return [
        _subscription_out(
            row,
            organization=organization,
            account=_account_out(
                snapshots.get(row.account_id),
                row.account_id,
                timestamp=row.updated_at,
                base_url=base_url,
            ),
        )
        for row in rows
    ]


async def review_follow_request(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    approve: bool,
    reason: str | None = None,
) -> None:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    row = await db.scalar(
        select(OrganizationSubscription).where(
            OrganizationSubscription.id == request_id,
            OrganizationSubscription.organization_id == organization.id,
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "关注申请不存在")
    if row.state != SUB_PENDING:
        raise BizError(CommonErr.CONFLICT, "该申请已处理")
    row.state = SUB_ACCEPTED if approve else SUB_REJECTED
    row.reviewed_at = now_iso()
    row.reviewed_by_account_id = account_id
    row.reject_reason = None if approve else reason
    await db.flush()


@account_data
async def list_subscribers(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    *,
    offset: int,
    take: int,
    base_url: str,
) -> tuple[list[SubscriberOut], int]:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    base = select(OrganizationSubscription).where(
        OrganizationSubscription.organization_id == organization.id,
        OrganizationSubscription.state == SUB_ACCEPTED,
        OrganizationSubscription.ended_at.is_(None),
    )
    total = int(
        (await db.scalar(select(func.count()).select_from(base.subquery()))) or 0
    )
    rows = list(
        (
            await db.execute(
                base.order_by(
                    OrganizationSubscription.created_at, OrganizationSubscription.id
                )
                .offset(offset)
                .limit(take)
            )
        ).scalars()
    )
    snapshots = (
        await get_user_snapshot_batch(db, user_ids=[row.account_id for row in rows])
        if rows
        else {}
    )
    return (
        [
            SubscriberOut(
                subscription=_subscription_out(
                    row,
                    account=_account_out(
                        snapshots.get(row.account_id),
                        row.account_id,
                        timestamp=row.updated_at,
                        base_url=base_url,
                    ),
                ),
                account=_account_out(
                    snapshots.get(row.account_id),
                    row.account_id,
                    timestamp=row.updated_at,
                    base_url=base_url,
                ),
            )
            for row in rows
        ],
        total,
    )


async def add_subscriber(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    target_id: uuid.UUID,
) -> None:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    if await get_user_snapshot(db, user_id=target_id) is None:
        raise BizError(CommonErr.NOT_FOUND, "目标用户不存在")
    row = await _get_subscription(db, organization.id, target_id)
    if row is None:
        db.add(
            OrganizationSubscription(
                organization_id=organization.id,
                account_id=target_id,
                state=SUB_ACCEPTED,
                notify=True,
            )
        )
    else:
        row.state = SUB_ACCEPTED
        row.ended_at = None
        row.reject_reason = None
    await db.flush()


async def remove_subscriber(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    target_id: uuid.UUID,
) -> None:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    row = await _get_subscription(db, organization.id, target_id)
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "订阅不存在")
    await db.delete(row)
    await db.flush()


async def _latest_post_stats(
    db: AsyncSession, organization_ids: list[uuid.UUID]
) -> dict[uuid.UUID, datetime.datetime]:
    """各组织最新已发布帖时间（订阅条排序用；无帖子的组织不在结果里）。"""
    if not organization_ids:
        return {}
    from app.modules.posts.models import Post

    rows = (
        await db.execute(
            select(Post.organization_id, func.max(Post.published_at))
            .where(
                Post.organization_id.in_(organization_ids),
                Post.deleted_at.is_(None),
                Post.drafted_at.is_(None),
                Post.published_at.is_not(None),
            )
            .group_by(Post.organization_id)
        )
    ).all()
    return {
        organization_id: latest
        for organization_id, latest in rows
        if organization_id is not None and latest is not None
    }


async def my_subscriptions(
    db: AsyncSession,
    account_id: uuid.UUID,
    *,
    offset: int,
    take: int,
    order: str | None = None,
) -> tuple[list[SubscriptionWithStatusOut], int]:
    base = (
        select(OrganizationSubscription, Organization)
        .join(Organization, Organization.id == OrganizationSubscription.organization_id)
        .where(
            OrganizationSubscription.account_id == account_id,
            OrganizationSubscription.state == SUB_ACCEPTED,
            OrganizationSubscription.ended_at.is_(None),
            Organization.deleted_at.is_(None),
        )
    )
    total = int(
        (
            await db.scalar(
                select(func.count()).select_from(
                    select(OrganizationSubscription.id)
                    .where(
                        OrganizationSubscription.account_id == account_id,
                        OrganizationSubscription.state == SUB_ACCEPTED,
                        OrganizationSubscription.ended_at.is_(None),
                    )
                    .subquery()
                )
            )
        )
        or 0
    )
    rows = (
        await db.execute(
            base.order_by(
                OrganizationSubscription.created_at, OrganizationSubscription.id
            )
            .offset(offset)
            .limit(take)
        )
    ).all()
    latest = await _latest_post_stats(db, [organization.id for _, organization in rows])
    items = [
        SubscriptionWithStatusOut(
            subscription=_subscription_out(row, organization=organization),
            is_live=False,
            latest_content_at=latest.get(organization.id),
            has_new_content=(
                latest.get(organization.id) is not None
                and (
                    row.last_read_at is None
                    or latest[organization.id] > row.last_read_at
                )
            ),
        )
        for row, organization in rows
    ]
    if order == "latest_posted_at":
        items.sort(
            key=lambda item: (
                item.latest_content_at
                or datetime.datetime.min.replace(tzinfo=datetime.UTC)
            ),
            reverse=True,
        )
    return items, total


async def get_read_status(
    db: AsyncSession, organization: Organization, account_id: uuid.UUID
) -> dict:
    row = await _get_subscription(db, organization.id, account_id)
    if row is None or row.state != SUB_ACCEPTED or row.ended_at is not None:
        raise BizError(CommonErr.NOT_FOUND, "未订阅该组织")
    latest = (await _latest_post_stats(db, [organization.id])).get(organization.id)
    return {
        "subscription": _subscription_out(row).model_dump(mode="json"),
        "latest_content_at": latest,
        "has_new_content": latest is not None
        and (row.last_read_at is None or latest > row.last_read_at),
    }


async def update_read_status(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    last_read_at: datetime.datetime | None,
) -> dict:
    row = await _get_subscription(db, organization.id, account_id)
    if row is None or row.state != SUB_ACCEPTED or row.ended_at is not None:
        raise BizError(CommonErr.NOT_FOUND, "未订阅该组织")
    read_at = last_read_at or now_iso()
    row.last_read_at = (
        read_at.replace(tzinfo=datetime.UTC) if read_at.tzinfo is None else read_at
    )
    await db.flush()
    return await get_read_status(db, organization, account_id)


async def mark_all_read(db: AsyncSession, account_id: uuid.UUID) -> dict:
    rows = (
        await db.execute(
            select(OrganizationSubscription).where(
                OrganizationSubscription.account_id == account_id,
                OrganizationSubscription.state == SUB_ACCEPTED,
            )
        )
    ).scalars()
    now = now_iso()
    count = 0
    for row in rows:
        row.last_read_at = now
        count += 1
    await db.flush()
    return {"updated_count": count}


async def update_subscription_notify(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    notify: bool,
) -> SubscriptionOut:
    row = await _get_subscription(db, organization.id, account_id)
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "未订阅该组织")
    row.notify = notify
    await db.flush()
    return _subscription_out(row, organization=organization)


# ── 统计 / 热度 / 评级 ────────────────────────────────────────────────


async def _member_account_ids(
    db: AsyncSession, organization_id: uuid.UUID
) -> list[uuid.UUID]:
    rows = (
        await db.execute(
            select(OrganizationMember.account_id).where(
                OrganizationMember.organization_id == organization_id,
                OrganizationMember.joined_at.is_not(None),
            )
        )
    ).scalars()
    return list(rows)


async def stats(db: AsyncSession, organization: Organization) -> StatsOut:
    author_ids = await _member_account_ids(db, organization.id)
    totals = await content_port.author_totals(db, author_ids)
    posts = sum(count for count, _ in totals.values())
    likes = sum(likes for _, likes in totals.values())
    reactions = await content_port.author_reaction_totals(db, author_ids)
    downvotes = sum(down for _, down in reactions.values())
    from app.modules.stickers.service import sticker_stats

    sticker_packs, stickers = await sticker_stats(db, [organization.id])
    return StatsOut(
        posts_created=posts,
        sticker_packs_created=sticker_packs,
        stickers_created=stickers,
        upvote_received=likes,
        downvote_received=downvotes,
    )


async def heatmap(db: AsyncSession, organization: Organization) -> HeatmapOut:
    end = now_iso()
    start = end - datetime.timedelta(days=364)
    author_ids = await _member_account_ids(db, organization.id)
    counts = await content_port.daily_published_counts(
        db, author_ids, start=start, end=end
    )
    return HeatmapOut(
        unit="day",
        period_start=start,
        period_end=end,
        items=[
            HeatmapItemOut(date=day, count=count)
            for day, count in sorted(counts.items())
        ],
    )


async def _ratings(
    db: AsyncSession,
) -> list[tuple[Organization, int]]:
    """按「成员内容收到的点赞总和」给全部组织打分并降序。"""
    organizations = list(
        (
            await db.execute(
                select(Organization)
                .where(Organization.deleted_at.is_(None))
                .order_by(Organization.created_at, Organization.id)
            )
        ).scalars()
    )
    if not organizations:
        return []
    member_rows = (
        await db.execute(
            select(
                OrganizationMember.organization_id, OrganizationMember.account_id
            ).where(OrganizationMember.joined_at.is_not(None))
        )
    ).all()
    authors_by_publisher: dict[uuid.UUID, list[uuid.UUID]] = {}
    for organization_id, account_id in member_rows:
        authors_by_publisher.setdefault(organization_id, []).append(account_id)
    all_authors = [account_id for _, account_id in member_rows]
    totals = await content_port.author_totals(db, all_authors)
    scored = [
        (
            organization,
            sum(
                totals.get(author, (0, 0))[1]
                for author in authors_by_publisher.get(organization.id, [])
            ),
        )
        for organization in organizations
    ]
    scored.sort(key=lambda item: (-item[1], item[0].created_at, item[0].id))
    return scored


def _grade(percentile: float) -> str:
    if percentile >= 95:
        return "S"
    if percentile >= 80:
        return "A"
    if percentile >= 60:
        return "B"
    if percentile >= 40:
        return "C"
    return "D"


def _percentile(rank: int, total: int) -> float:
    if total <= 0:
        return 0.0
    return round((total - rank + 1) / total * 100, 1)


async def rating_overview(
    db: AsyncSession, organization: Organization
) -> RatingOverviewOut:
    scored = await _ratings(db)
    total = len(scored)
    for index, (candidate, score) in enumerate(scored):
        if candidate.id != organization.id:
            continue
        if score <= 0:
            raise BizError(CommonErr.NOT_FOUND, "该组织暂无评级")
        rank = index + 1
        percentile = _percentile(rank, total)
        return RatingOverviewOut(
            rating=float(score),
            rank=rank,
            total_publishers=total,
            percentile=percentile,
            grade=_grade(percentile),
        )
    raise BizError(CommonErr.NOT_FOUND, "该组织暂无评级")


async def leaderboard(
    db: AsyncSession, *, offset: int, take: int
) -> tuple[list[LeaderboardEntryOut], int]:
    scored = await _ratings(db)
    total = len(scored)
    entries: list[LeaderboardEntryOut] = []
    for rank, (organization, score) in enumerate(
        scored[offset : offset + take], start=offset + 1
    ):
        percentile = _percentile(rank, total)
        entries.append(
            LeaderboardEntryOut(
                publisher_id=str(organization.id),
                name=organization.name,
                nick=organization.nick,
                picture=_file_ref(organization.picture_id),
                rating=float(score),
                rank=rank,
                percentile=percentile,
                grade=_grade(percentile),
            )
        )
    return entries, total


async def search_organizations(
    db: AsyncSession, query: str, *, limit: int = 20
) -> list[OrganizationOut]:
    term = f"%{query.strip()}%"
    rows = (
        await db.execute(
            select(Organization)
            .where(
                Organization.deleted_at.is_(None),
                or_(Organization.name.ilike(term), Organization.nick.ilike(term)),
            )
            .order_by(Organization.created_at, Organization.id)
            .limit(limit)
        )
    ).scalars()
    return [organization_out(p) for p in rows]


# ── 验证域名 ──────────────────────────────────────────────────────────


async def _fetch_well_known(domain: str) -> str:
    """拉取验证文件；测试可 monkeypatch 本函数避免出网。"""
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
        response = await client.get(f"https://{domain}{DOMAIN_VERIFICATION_PATH}")
        response.raise_for_status()
        return response.text


async def list_domains(
    db: AsyncSession, organization: Organization, account_id: uuid.UUID
) -> list[VerifiedDomainOut]:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    rows = (
        await db.execute(
            select(OrganizationVerifiedDomain)
            .where(OrganizationVerifiedDomain.organization_id == organization.id)
            .order_by(
                OrganizationVerifiedDomain.created_at,
                OrganizationVerifiedDomain.id,
            )
        )
    ).scalars()
    return [
        VerifiedDomainOut(
            id=str(row.id),
            publisher_id=str(row.organization_id),
            domain=row.domain,
            status=row.status,
            verified_at=row.verified_at,
            last_checked_at=row.last_checked_at,
            failed_attempts=row.failed_attempts,
            last_error=row.last_error,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row in rows
    ]


async def add_domain(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    domain: str,
) -> VerifiedDomainOut:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    normalized = domain.strip().lower()
    if not _DOMAIN_RE.fullmatch(normalized):
        raise BizError(CommonErr.INVALID_INPUT, "域名格式不正确")
    exists = await db.scalar(
        select(OrganizationVerifiedDomain.id).where(
            OrganizationVerifiedDomain.organization_id == organization.id,
            OrganizationVerifiedDomain.domain == normalized,
        )
    )
    if exists is not None:
        raise BizError(CommonErr.CONFLICT, "该域名已添加")
    row = OrganizationVerifiedDomain(
        organization_id=organization.id, domain=normalized, status=0
    )
    db.add(row)
    await db.flush()
    await db.refresh(row)
    return VerifiedDomainOut(
        id=str(row.id),
        publisher_id=str(row.organization_id),
        domain=row.domain,
        status=row.status,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def delete_domain(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    domain_id: uuid.UUID,
) -> None:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    row = await db.scalar(
        select(OrganizationVerifiedDomain).where(
            OrganizationVerifiedDomain.id == domain_id,
            OrganizationVerifiedDomain.organization_id == organization.id,
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "域名不存在")
    await db.delete(row)
    await db.flush()


async def recheck_domain(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    domain_id: uuid.UUID,
) -> VerifiedDomainOut:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    row = await db.scalar(
        select(OrganizationVerifiedDomain).where(
            OrganizationVerifiedDomain.id == domain_id,
            OrganizationVerifiedDomain.organization_id == organization.id,
        )
    )
    if row is None:
        raise BizError(CommonErr.NOT_FOUND, "域名不存在")
    row.last_checked_at = now_iso()
    try:
        body = await _fetch_well_known(row.domain)
    except Exception as exc:  # 网络/HTTP/证书错误一律记为验证失败
        row.status = 2
        row.failed_attempts += 1
        row.last_error = str(exc)[:500]
    else:
        lines = {line.strip().lower() for line in body.splitlines()}
        if organization.name.lower() in lines:
            row.status = 1
            row.verified_at = now_iso()
            row.last_error = None
        else:
            row.status = 2
            row.failed_attempts += 1
            row.last_error = (
                f"未在 {DOMAIN_VERIFICATION_PATH} 中找到 {organization.name}"
            )
    await db.flush()
    await db.refresh(row)
    return VerifiedDomainOut(
        id=str(row.id),
        publisher_id=str(row.organization_id),
        domain=row.domain,
        status=row.status,
        verified_at=row.verified_at,
        last_checked_at=row.last_checked_at,
        failed_attempts=row.failed_attempts,
        last_error=row.last_error,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


# ── 标签 ──────────────────────────────────────────────────────────────


async def _tag_out(db: AsyncSession, tag: PostTag) -> TagOut:
    owner = None
    if tag.owner_organization_id is not None:
        owner = await db.scalar(
            select(Organization).where(
                Organization.id == tag.owner_organization_id,
                Organization.deleted_at.is_(None),
            )
        )
    return TagOut(
        id=str(tag.id),
        slug=tag.slug,
        name=tag.name,
        description=tag.description,
        owner_publisher_id=(
            str(tag.owner_organization_id)
            if tag.owner_organization_id is not None
            else None
        ),
        owner_publisher=organization_out(owner) if owner is not None else None,
        is_protected=tag.is_protected,
        is_event=tag.is_event,
        event_ends_at=tag.event_ends_at,
        created_at=tag.created_at,
        updated_at=tag.updated_at,
    )


async def get_tag(db: AsyncSession, slug: str) -> TagOut:
    tag = await db.scalar(select(PostTag).where(PostTag.slug == slug.strip().lower()))
    if tag is None:
        raise BizError(CommonErr.NOT_FOUND, "标签不存在")
    return await _tag_out(db, tag)


async def tag_quota(
    db: AsyncSession, organization: Organization, account_id: uuid.UUID
) -> TagQuotaOut:
    await require_role(db, organization, account_id, ROLE_MEMBER)
    rows = (
        await db.execute(
            select(PostTag)
            .where(PostTag.owner_organization_id == organization.id)
            .order_by(PostTag.created_at, PostTag.id)
        )
    ).scalars()
    owned = list(rows)
    protected = sum(1 for tag in owned if tag.is_protected)
    return TagQuotaOut(
        total=PROTECTED_TAG_TOTAL,
        used=protected,
        remaining=max(PROTECTED_TAG_TOTAL - protected, 0),
        records=[
            TagRecordOut(
                id=str(tag.id),
                slug=tag.slug,
                name=tag.name,
                description=tag.description,
                is_protected=tag.is_protected,
                is_event=tag.is_event,
                event_ends_at=tag.event_ends_at,
            )
            for tag in owned
        ],
    )


async def create_tag(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    slug: str,
    name: str | None,
    description: str | None,
) -> TagOut:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    normalized = slug.strip().lower()
    if not _SLUG_RE.fullmatch(normalized):
        raise BizError(CommonErr.INVALID_INPUT, "标签 slug 格式不正确")
    exists = await db.scalar(select(PostTag.id).where(PostTag.slug == normalized))
    if exists is not None:
        raise BizError(CommonErr.CONFLICT, "标签已存在")
    tag = PostTag(
        slug=normalized,
        name=name,
        description=description,
        owner_organization_id=organization.id,
    )
    db.add(tag)
    await db.flush()
    await db.refresh(tag)
    return await _tag_out(db, tag)


async def update_tag(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    slug: str,
    name: str | None,
    description: str | None,
) -> TagOut:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    tag = await db.scalar(select(PostTag).where(PostTag.slug == slug.lower()))
    if tag is None:
        raise BizError(CommonErr.NOT_FOUND, "标签不存在")
    if tag.owner_organization_id != organization.id:
        raise BizError(CommonErr.FORBIDDEN, "标签不属于该组织")
    if name is not None:
        tag.name = name
    if description is not None:
        tag.description = description
    await db.flush()
    return await _tag_out(db, tag)


async def claim_tag(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    slug: str,
) -> TagOut:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    tag = await db.scalar(select(PostTag).where(PostTag.slug == slug.lower()))
    if tag is None:
        raise BizError(CommonErr.NOT_FOUND, "标签不存在")
    if tag.owner_organization_id is None:
        tag.owner_organization_id = organization.id
    elif tag.owner_organization_id != organization.id:
        raise BizError(CommonErr.CONFLICT, "标签已被其他组织拥有")
    await db.flush()
    return await _tag_out(db, tag)


async def release_tag(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    slug: str,
) -> TagOut:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    tag = await db.scalar(select(PostTag).where(PostTag.slug == slug.lower()))
    if tag is None:
        raise BizError(CommonErr.NOT_FOUND, "标签不存在")
    if tag.owner_organization_id != organization.id:
        raise BizError(CommonErr.FORBIDDEN, "标签不属于该组织")
    tag.owner_organization_id = None
    tag.is_protected = False
    await db.flush()
    return await _tag_out(db, tag)


async def set_tag_protection(
    db: AsyncSession,
    organization: Organization,
    account_id: uuid.UUID,
    slug: str,
    is_protected: bool,
) -> TagOut:
    await require_role(db, organization, account_id, ROLE_MANAGER)
    tag = await db.scalar(select(PostTag).where(PostTag.slug == slug.lower()))
    if tag is None:
        raise BizError(CommonErr.NOT_FOUND, "标签不存在")
    if tag.owner_organization_id != organization.id:
        raise BizError(CommonErr.FORBIDDEN, "标签不属于该组织")
    if is_protected and not tag.is_protected:
        used = int(
            (
                await db.scalar(
                    select(func.count()).where(
                        PostTag.owner_organization_id == organization.id,
                        PostTag.is_protected.is_(True),
                    )
                )
            )
            or 0
        )
        if used >= PROTECTED_TAG_TOTAL:
            raise BizError(CommonErr.CONFLICT, "受保护标签配额已用完")
    tag.is_protected = is_protected
    await db.flush()
    return await _tag_out(db, tag)


@account_data
async def build_account(
    db: AsyncSession, account_id: uuid.UUID, *, base_url: str
) -> AccountOut | None:
    snapshot = await get_user_snapshot(db, user_id=account_id)
    if snapshot is None:
        return None
    return _account_out(snapshot, account_id, timestamp=now_iso(), base_url=base_url)
