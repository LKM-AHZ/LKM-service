"""专栏连载单轨收敛验收：列连载只存在 content_items（content_type='column_post'）。

覆盖：columns 发布写进统一内容表并回落兜底板块 / 专栏挂板块时沿用其 board_id /
content 侧建的 column_post 能被 columns 列表与详情读到 / feed 的 column 源读同一张表。
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.err import BizError
from app.modules.columns import feed_api as columns_feed
from app.modules.columns.models import Column
from app.modules.columns.schemas import ColumnPostCreate
from app.modules.columns.service import create_post, get_post, list_posts
from app.modules.content.boards.schemas import BoardCreate
from app.modules.content.boards.service import create_board_ex
from app.modules.content.models import ContentItem
from app.modules.content.schemas import ContentItemCreate
from app.modules.content.service import create_item
from tests.conftest import AuthUser, auth_user_uid


async def _au(auth_db: AsyncSession, username: str = "conv_author") -> AuthUser:
    return await auth_user_uid(
        auth_db,
        username=username,
        email=f"{username}@example.com",
        nickname=username,
        account_level="normal",
    )


async def _column(
    db: AsyncSession, owner_id: uuid.UUID, *, board_id: uuid.UUID | None = None
) -> Column:
    col = Column(
        owner_id=owner_id,
        title="收敛专栏",
        description="d",
        slug=f"conv-{uuid.uuid4().hex[:8]}",
        board_id=board_id,
    )
    db.add(col)
    await db.flush()
    return col


async def test_create_post_writes_content_item_and_fallback_board(
    db: AsyncSession, auth_db: AsyncSession
) -> None:
    user = await _au(auth_db)
    col = await _column(db, user.id)
    assert col.board_id is None

    post = await create_post(
        db,
        col.id,
        ColumnPostCreate(title="连载一", summary="摘要", content="正文内容"),
        user.id,
    )

    item = await db.get(ContentItem, post.id)
    assert item is not None
    assert item.content_type == "column_post"
    assert item.column_id == col.id
    assert item.author_id == user.id
    assert item.status == "published"
    assert item.published_at is not None
    assert item.excerpt == "正文内容"

    from app.modules.content.models import Board

    fallback_board = await db.get(Board, item.board_id)
    assert fallback_board is not None
    assert fallback_board.slug == "columns"
    assert fallback_board.title == "专栏"
    # 兜底只落在内容行上，不改写专栏自身归属
    assert await db.scalar(select(Column.board_id).where(Column.id == col.id)) is None

    listed = await list_posts(db, col.id)
    assert listed.total == 1
    assert listed.items[0].id == post.id
    assert (await get_post(db, post.id, col.id)).id == post.id


async def test_create_post_uses_column_board(
    db: AsyncSession, auth_db: AsyncSession
) -> None:
    user = await _au(auth_db, "conv_board_author")
    board = await create_board_ex(
        db, BoardCreate(slug="conv-math", title="数学", description="d"), None
    )
    col = await _column(db, user.id, board_id=board.id)

    post = await create_post(
        db, col.id, ColumnPostCreate(title="t", content="c"), user.id
    )
    item = await db.get(ContentItem, post.id)
    assert item is not None
    assert item.board_id == board.id


async def test_content_item_column_post_visible_in_columns_read(
    db: AsyncSession,
    auth_db: AsyncSession,
    auth_seam_realm: None,
) -> None:
    user = await _au(auth_db, "conv_content_author")
    board = await create_board_ex(
        db, BoardCreate(slug="conv-board", title="板块", description="d"), None
    )
    col = await _column(db, user.id, board_id=board.id)

    created = await create_item(
        db,
        user.id,
        ContentItemCreate(
            content_type="column_post",
            board_id=board.id,
            column_id=col.id,
            title="来自统一入口",
            content="统一内容表里的连载",
        ),
    )

    listed = await list_posts(db, col.id)
    assert listed.total == 1
    assert listed.items[0].id == created.id
    fetched = await get_post(db, created.id, column_id=col.id)
    assert fetched.id == created.id

    with pytest.raises(BizError):
        await get_post(db, created.id, column_id=uuid.uuid4())


async def test_feed_column_source_reads_content_items(
    db: AsyncSession, auth_db: AsyncSession
) -> None:
    user = await _au(auth_db, "conv_feed_author")
    board = await create_board_ex(
        db, BoardCreate(slug="conv-feed", title="流", description="d"), None
    )
    col = await _column(db, user.id, board_id=board.id)
    author = user.id

    published = ContentItem(
        content_type="column_post",
        board_id=board.id,
        column_id=col.id,
        author_id=author,
        title="已发布",
        excerpt="e",
        content="c",
        status="published",
    )
    draft = ContentItem(
        content_type="column_post",
        board_id=board.id,
        column_id=col.id,
        author_id=author,
        title="草稿",
        excerpt="e",
        content="c",
        status="draft",
    )
    db.add_all([published, draft])
    await db.flush()

    stmt = columns_feed.select_source(
        author_ids=None,
        board_ids=None,
        before_time=None,
        before_id=None,
        after_time=None,
        after_id=None,
        limit=50,
    )
    rows = (await db.execute(stmt)).scalars().all()
    ids = {r.id for r in rows}
    assert published.id in ids
    assert draft.id not in ids
