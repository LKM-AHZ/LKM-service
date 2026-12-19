"""projects 域的时间线源查询（供 feed 读取）。

板块归属接入后补上 ``board_ids`` 过滤与板块可见性过滤（原先形参接收后从不使用）。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.sql import Select

from app.contracts.feed import cursor_order
from app.modules.projects.models import Project
from app.ports import content as content_port


def select_source(
    *,
    author_ids: set[uuid.UUID] | None,
    board_ids: set[uuid.UUID] | None,
    before_time: datetime.datetime | None,
    before_id: uuid.UUID | None,
    after_time: datetime.datetime | None,
    after_id: uuid.UUID | None,
    limit: int,
) -> Select[Any]:
    """活跃项目的按游标一窗。

    ``author_ids`` / ``board_ids`` 取并集（关注作者 **或** 关注板块），与 discussion /
    qa 源一致；两者皆 ``None`` 时不加作者与板块条件。
    """
    conditions: list[Any] = [Project.status == "active"]
    # 板块可见性：挂在已停用/私有板块上的项目不进时间线；未归属板块（NULL）照常可见。
    conditions.append(
        or_(
            Project.board_id.is_(None),
            Project.board_id.in_(content_port.visible_board_ids_select()),
        )
    )
    if author_ids is not None:
        follow_cond = Project.applicant_id.in_(author_ids)
        if board_ids:
            follow_cond = follow_cond | Project.board_id.in_(board_ids)
        conditions.append(follow_cond)
    order_by = cursor_order(
        Project.created_at,
        Project.id,
        conditions,
        before_time,
        before_id,
        after_time,
        after_id,
    )
    return select(Project).where(*conditions).order_by(*order_by).limit(limit)
