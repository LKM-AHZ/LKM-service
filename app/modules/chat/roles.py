"""房间成员角色层级。
三级权限：``owner`` > ``admin`` > ``member``
"""

from __future__ import annotations

from app.err import BizError, CommonErr

OWNER = "owner"
ADMIN = "admin"
MEMBER = "member"

#: 角色权重；未知/缺失角色按最低权限处理，避免脏数据放大权限。
_RANK = {MEMBER: 0, ADMIN: 1, OWNER: 2}

#: 能对其他成员执行管理动作的最低角色集合。
MANAGER_ROLES = frozenset({OWNER, ADMIN})

#: 可经接口直接授予的角色；群主只能通过转让产生，不能直接任命。
ASSIGNABLE_ROLES = frozenset({ADMIN, MEMBER})


def rank(role: str | None) -> int:
    return _RANK.get(role or MEMBER, 0)


def is_manager(role: str | None) -> bool:
    """能否对其他成员执行管理动作（与目标层级无关）。"""
    return role in MANAGER_ROLES


def can_manage(actor_role: str | None, target_role: str | None) -> bool:
    """``actor`` 能否管理 ``target``：要求严格更高一级。

    管理员之间互不可管；群主不可被任何人管理。
    """
    return rank(actor_role) > rank(target_role)


def require_can_manage(
    actor_role: str | None, target_role: str | None, *, action: str
) -> None:
    """[can_manage] 的抛错版本，消息里带上动作名便于定位。"""
    if not can_manage(actor_role, target_role):
        raise BizError(
            CommonErr.FORBIDDEN,
            f"Cannot {action} a member with role '{target_role or MEMBER}'",
        )
