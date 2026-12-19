"""问答（QA）域的时间线源查询（供 feed 读取）。

查询条件与游标语义留在属主域，feed 只做 ``FeedItem`` 映射。步骤 9 切片 1 自
``content.feed_api`` 迁出，SQL 逐字不变；板块归属接入后补上 ``board_ids`` 过滤与
板块可见性过滤（原先形参接收后从不使用）。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.sql import Select

from app.contracts.feed import cursor_order
from app.modules.qa.models import QAQuestion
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
    """取一窗问答源行（未执行）：仅 open/accepted 可见。

    ``author_ids`` / ``board_ids`` 的关系与 discussion 源一致——follow 流是
    「我关注的作者 **或** 我关注的板块」，两者取并集而非交集；两者皆 ``None``
    （hot 流 / fanout 全量扫描）时不加作者与板块条件。
    """
    conditions: list[Any] = [QAQuestion.status.in_(["open", "accepted"])]
    # 板块可见性：挂在已停用/私有板块上的提问不进时间线；未归属板块（NULL）照常可见。
    conditions.append(
        or_(
            QAQuestion.board_id.is_(None),
            QAQuestion.board_id.in_(content_port.visible_board_ids_select()),
        )
    )
    if author_ids is not None:
        follow_cond = QAQuestion.author_id.in_(author_ids)
        if board_ids:
            follow_cond = follow_cond | QAQuestion.board_id.in_(board_ids)
        conditions.append(follow_cond)
    order_by = cursor_order(
        QAQuestion.created_at,
        QAQuestion.id,
        conditions,
        before_time,
        before_id,
        after_time,
        after_id,
    )
    return select(QAQuestion).where(*conditions).order_by(*order_by).limit(limit)
