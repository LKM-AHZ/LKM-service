"""专栏（columns）域的时间线源（供 feed 读取）。

连载已收敛进统一内容表 ``content_items``（``content_type='column_post'``），
源查询条件/可见性过滤归 content 域 ``content.feed_api`` 所有；这里只保留 columns 域
端口名 ``select_feed_source`` 的薄转发，签名与其余源保持一致。
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy.sql import Select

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
    """取一窗已发布专栏连载（未执行）：``author_ids`` / ``board_ids`` 取并集。"""
    return content_port.select_feed_source(
        "column",
        author_ids=author_ids,
        board_ids=board_ids,
        before_time=before_time,
        before_id=before_id,
        after_time=after_time,
        after_id=after_id,
        limit=limit,
    )
