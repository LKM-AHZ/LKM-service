"""AUTH 内部授权/升权写原语（M3.B S2）：把身份“升权写面”收进 auth 域(在 auth 进程/库内执行)。

背景：exam/service ``_apply_unlock`` 与 projects/service ``_apply_incubation`` 目前在**业务进程**
本地直改 ``User.account_level / Profile.role / User.token_version``——这是拆库后**业务物理不可达
auth 行**而必须外移到 auth 的写面（Phase 4 接线，把业务侧改为经 auth internal 写缝调用本原语）。
本模块把这些“单向升权 + 升格才 token 失效 + 发 user 事件”的权威语义复刻成 auth 内的独立原语，
语义与现存实现**一一对等**（只单向提升、不降级、有改动才 token bump → 发 ``user.updated``）。

不变量（与 service_auth/events 同落位）：升权写面应在 auth 进程的 auth 独立库事务内执行；
真实提升发生时递增 ``token_version`` 使旧令牌失效并按需入队 ``notify_user_updated`` 失效快照
（经 outbox；未配消息总线时门控直返 fail-open）。调用方负责 commit/close。
"""

from __future__ import annotations

import datetime as _dt
import uuid

from sqlalchemy import select

from auth import events, user_http
from auth.account_state import lock_is_active
from auth.admission import admission_is_active
from auth.models import User
from auth.repository import (
    ProfileRepository,
    RevokedAccessTokenRepository,
    UserRepository,
    UserRoleRepository,
)
from core.db.repository import DbSession
from core.err import BizError, CommonErr
from core.rbac_roles import (
    SSD_CONSTRAINTS,
    activated_roles,
    authorized_roles,
    satisfies_constraints,
)

_LEVEL_RANK = {"local": 0, "normal": 1, "admin": 2}
# 考试 unlock_role 的取值域只有 columnist/author（见 exam/seed），管理侧与培育侧角色
# （create_admin/admin_ops 写 "admin"，grant_incubation 写 "incubated_member"）排在内容
# 角色之上：它们在 DEFAULT_GRANTS 里各有复合角色条目，一旦被 unlock_role 覆盖就会变成
# 无授权条的组合（如 admin:columnist）→ 该用户静默掉到零权限。
_ROLE_RANK = {
    "member": 0,
    "columnist": 1,
    "author": 2,
    "incubated_member": 3,
    "org_member": 4,
    "admin": 5,
    "super_admin": 6,
}


# —— 令牌“存活/权威”判定（拆库后 auth 侧裁决；monolith deps seam 以此为单一事实源）——

# reason 码缺省；给 monolith 一个可映射的稳定 cause 以抛对应 BizError。
CAUSE_NOT_FOUND = "not_found"
CAUSE_LOCKED = "locked"
CAUSE_SESSION_REVOKED = "session_revoked"
CAUSE_PASSWORD_CHANGED = "password_changed"
CAUSE_NOT_ADMIN = "not_admin"
# 令牌刷新容忍的时钟偏差（秒），与 admin/deps 的 5s 容差一致。
_IAT_TOLERANCE = _dt.timedelta(seconds=5)


async def authorize_user(
    db: DbSession,
    *,
    user_id: uuid.UUID,
    expect_token_version: int,
    iat_ts: float | int | None,
    require_admin: bool,
    jti: str | None = None,
    selected_roles: tuple[str, ...] | None = None,
) -> dict[str, object]:
    """在 auth 库内裁决一个由 `{user_id, token_version, iat(sec)}` 描述的会话是否仍存活。

    这是 monolith ``get_current_user``/``get_current_admin`` 在 seam 开启时委托的权限真值
    判定：查 User+Profile 做——存在性 / 是否锁定 / token_version 是否被提升 / updated_at 是否晚于
    签发的 iat（改密撤销）——并返回 auth 侧的【权威 account_level + role】与是否 admin 达标。
    返回 ``{ok, cause, account_level, role, active_roles}``：
      ok=True  → 用户存活且（require_admin 时）已是 admin；角色集合从 auth 库实时计算。
      ok=False → cause 给出拒绝原因（not_found/locked/session_revoked/password_changed/not_admin）。
    只读判定（不落库改动、不发事件）；调用方（内部端点）负责 commit/close。
    """
    # jti 单枚 token 撤销（admin 单设备登出走这条）：关掉 Redis 持久化后 jti 黑名单不再跨重启
    # 存活，本表是权威判据。放最前——不依赖用户是否存在，撤销即拒。
    if jti and await RevokedAccessTokenRepository(db).is_revoked(jti):
        return {
            "ok": False,
            "cause": CAUSE_SESSION_REVOKED,
            "account_level": None,
            "role": None,
        }

    user = await UserRepository(db).get_with_profile(user_id)
    if user is None:
        return {
            "ok": False,
            "cause": CAUSE_NOT_FOUND,
            "account_level": None,
            "role": None,
        }

    if lock_is_active(user):
        return {"ok": False, "cause": CAUSE_LOCKED, "account_level": None, "role": None}
    if not admission_is_active(user):
        return {"ok": False, "cause": CAUSE_LOCKED, "account_level": None, "role": None}

    tv = int(expect_token_version or 0)
    if tv != int(user.token_version):
        return {
            "ok": False,
            "cause": CAUSE_SESSION_REVOKED,
            "account_level": None,
            "role": None,
        }

    if user.updated_at is not None and iat_ts is not None:
        try:
            token_time = _dt.datetime.fromtimestamp(float(iat_ts), tz=_dt.UTC)
        except (TypeError, ValueError, OverflowError):
            token_time = _dt.datetime.fromtimestamp(0, tz=_dt.UTC)
        if user.updated_at - token_time > _IAT_TOLERANCE:
            return {
                "ok": False,
                "cause": CAUSE_PASSWORD_CHANGED,
                "account_level": None,
                "role": None,
            }

    profile = user.profile
    role = profile.role if profile else "member"
    account_level = str(user.account_level)
    if require_admin and account_level != "admin":
        return {
            "ok": False,
            "cause": CAUSE_NOT_ADMIN,
            "account_level": None,
            "role": None,
        }

    assigned = await UserRoleRepository(db).list_roles(user_id)
    try:
        if not satisfies_constraints(
            authorized_roles(account_level, role, assigned), SSD_CONSTRAINTS
        ):
            raise ValueError("Assigned roles violate SSD")
        active = activated_roles(account_level, role, assigned, selected_roles)
    except ValueError:
        return {
            "ok": False,
            "cause": CAUSE_SESSION_REVOKED,
            "account_level": None,
            "role": None,
        }

    activated_at = getattr(user, "activated_at", None)
    return {
        "ok": True,
        "cause": None,
        "account_level": account_level,
        "role": role,
        "active_roles": active,
        # 业务进程拿不到 email/phone（快照冻结字段刻意不含 PII）：激活页需要的
        # 「已验证联系方式」与激活时刻就由裁决结论带出。
        "has_verified_contact": bool(
            getattr(user, "email", None) or getattr(user, "phone", None)
        ),
        "activated_at": (
            activated_at.isoformat()
            if isinstance(activated_at, _dt.datetime)
            else None
        ),
    }


def _rank_of(table: dict[str, int], value: object) -> int:
    return table.get(value, -1) if isinstance(value, str) else -1


async def _lock_user_row(db: DbSession, user_id: uuid.UUID) -> None:
    """升权前先对本用户的 ``users`` 行加行锁，令并发升权串行。

    「读当前 level/role → 判 rank → 分别 UPDATE」是 check-then-act：两次并发升权（两次考试
    提交，或考试解锁撞 grant_incubation）都会读到旧值、都通过 rank 检查，最后写者赢，存活值
    可能是较低的那个，破坏「只升不降」；还会多出一次 token_version bump 与重复 user.updated。
    READ COMMITTED 下 FOR UPDATE 会等对方提交后再返回最新行版本，故后续读取拿到的是新值。
    """
    await db.execute(select(User.id).where(User.id == user_id).with_for_update())


async def grant_exam_unlock(
    db: DbSession,
    user_id: uuid.UUID,
    *,
    unlock_level: str | None,
    unlock_role: str | None,
) -> int:
    """考试通过后的单向升权：account_level/Profile.role“只升不降”。

    语义对齐 exam/service._apply_unlock。返回 1=发生实际改动（已升权）并递增过 token_version 且
    入队 user.updated；0=无改动。调用方外层事务 commit 后改动生效、事件随事务持久/relay。
    """
    if not unlock_level and not unlock_role:
        # 无任何解锁目标：无动作（与现实现一致：_apply_unlock 头部早退）。
        return 0
    return await _apply_upgrades(
        db, user_id, unlock_level, unlock_role, reason="grant_exam_unlock"
    )


async def _apply_upgrades(
    db: DbSession,
    user_id: uuid.UUID,
    unlock_level: str | None,
    unlock_role: str | None,
    *,
    reason: str,
) -> int:
    """执行单向升权：有任一真实提升才 bump token + 失效；返回是否改（0/1）。"""
    await _lock_user_row(db, user_id)
    row = await UserRepository(db).get_level_and_role(user_id)
    if row is None:
        # 用户不存在（异常态，如业务并发删号）→ 与既有 _apply_unlock 相同：无动作不报错。
        return 0

    account_level, cur_role_raw = row
    cur_role = cur_role_raw if cur_role_raw else "member"
    changed = False

    if unlock_level is not None and _rank_of(_LEVEL_RANK, unlock_level) > _rank_of(
        _LEVEL_RANK, account_level
    ):
        await UserRepository(db).set_account_level(user_id, str(unlock_level))
        changed = True
    cur_role_rank = _rank_of(_ROLE_RANK, cur_role)
    # 表外角色（未来新增/脏数据）不参与比较：宁可不动，也不让考试解锁把它覆盖成降级。
    if (
        unlock_role is not None
        and cur_role_rank >= 0
        and _rank_of(_ROLE_RANK, unlock_role) > cur_role_rank
    ):
        await ProfileRepository(db).set_role(user_id, str(unlock_role))
        changed = True

    if changed:
        new_level = (
            str(unlock_level)
            if unlock_level is not None
            and _rank_of(_LEVEL_RANK, unlock_level)
            > _rank_of(_LEVEL_RANK, account_level)
            else account_level
        )
        new_role = (
            str(unlock_role)
            if unlock_role is not None
            and cur_role_rank >= 0
            and _rank_of(_ROLE_RANK, unlock_role) > cur_role_rank
            else cur_role
        )
        if not satisfies_constraints(
            authorized_roles(
                new_level, new_role, await UserRoleRepository(db).list_roles(user_id)
            ),
            SSD_CONSTRAINTS,
        ):
            raise BizError(CommonErr.INVALID_INPUT, "Upgrade violates SSD")
        await UserRepository(db).bump_token_version(user_id)
        await UserRepository(db).flush()
        # 升权即身份升迁 → user.updated 失效快照 + 使旧令牌作废（镜像 auth.service.upgrade_to_normal）
        await events.notify_user_updated(user_id)
        # §5.2 audit.permission_change：权限/等级真实变更才发（独立提交，见 auth.events docstring）
        await events.notify_audit_permission_change(user_id, reason)
        return 1
    return 0


async def grant_incubation(db: DbSession, user_id: uuid.UUID) -> int:
    """纳入成员升级（projects/service._apply_incubation 的 auth 侧语义）：

    - account_level 单向升 ``admin``（已是 admin 则不升）；
    - Profile.role 仅当当前为 ``member``/空 时置为 ``incubated_member``；
    - 有任一切实变更才 bump token + 发 user.updated。返回是否改（0/1）。
    """
    await _lock_user_row(db, user_id)
    row = await UserRepository(db).get_level_and_role(user_id)
    if row is None:
        # 与既有 _apply_incubation 一致：用户不存在 → 无动作不报错。
        return 0
    account_level, cur_role_raw = row
    cur_role = cur_role_raw if cur_role_raw else "member"
    changed = False

    if account_level != "admin":
        await UserRepository(db).set_account_level(user_id, "admin")
        changed = True
    if cur_role == "member":
        await ProfileRepository(db).set_role(user_id, "incubated_member")
        changed = True

    if changed:
        if not satisfies_constraints(
            authorized_roles(
                "admin",
                "incubated_member" if cur_role == "member" else cur_role,
                await UserRoleRepository(db).list_roles(user_id),
            ),
            SSD_CONSTRAINTS,
        ):
            raise BizError(CommonErr.INVALID_INPUT, "Upgrade violates SSD")
        await UserRepository(db).bump_token_version(user_id)
        await UserRepository(db).flush()
        await events.notify_user_updated(user_id)
        # §5.2 audit.permission_change：见 _apply_upgrades 的同款说明
        await events.notify_audit_permission_change(user_id, "grant_incubation")
        return 1
    return 0


async def grant_incubation_from_business(db: DbSession, user_id: uuid.UUID) -> int:
    """business supplier 触发"纳入成员升级"的单向升权（恒经 auth HTTP 写缝）。

    ``db`` 仅为保留既有调用签名：app realm 不持有 auth 库会话。
    """
    return await user_http.grant_via_seam(kind="incubation", user_id=user_id)


async def grant_exam_unlock_from_business(
    db: DbSession,
    user_id: uuid.UUID,
    *,
    unlock_level: str | None,
    unlock_role: str | None,
) -> int:
    """business supplier 触发"考试通过解锁"的单向升权（恒经 auth HTTP 写缝）。

    ``db`` 仅为保留既有调用签名：app realm 不持有 auth 库会话。
    """
    return await user_http.grant_via_seam(
        kind="exam_unlock",
        user_id=user_id,
        unlock_level=unlock_level,
        unlock_role=unlock_role,
    )
