"""统一内容表的示例帖子。用法：uv run python scripts/seed_posts.py

为社区信息流、板块列表和首页「精选专栏文章」卡片填充示例内容（幂等，按标题查重）。
写的是 ``content_items``（contentType 为 discussion / column_post 的统一表）：

- 讨论帖挂到现有板块（没有板块时建一个「测试综合」）；
- 专栏文章挂到现有专栏（没有专栏时建一个「示例专栏」），并标为精选，
  这样 GraphQL ``contentItems(contentType: "column_post")`` 的精选卡片有数据。

标题/摘要/正文由 Faker（固定 seed，重跑得到同一批标题，从而幂等）生成，
对象由 Factory Boy 组装；工厂只 ``build()``，写入仍走异步会话。

注意：``columns`` 域「原生发帖」的 ``column_posts`` 表是独立的权威存储，
本脚本不写它；专栏详情页的数据请先跑 ``scripts/seed_columns.py``。
"""

import asyncio
import datetime
import json
import uuid

import factory
from faker import Faker
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import new_worker_session as new_session
from app.modules.columns.models import Column, ColumnStatus
from app.modules.content.models import Board, ContentItem, ContentStatus, ContentType
from app.ports.users import ensure_demo_user

_AUTHOR_USERNAME = "seed_post_author"
_AUTHOR_NICKNAME = "示例作者"

_DISCUSSION_COUNT = 12
_COLUMN_POST_COUNT = 3

# Fixed seed: the generated titles are identical on every run, so the
# title-based existence check stays idempotent.
_fake = Faker("zh_CN")
_fake.seed_instance(20260101)


def _body(title: str) -> str:
    paragraphs = "\n\n".join(
        _fake.paragraph(nb_sentences=3) for _ in range(2)
    )
    return (
        f"# {title}\n\n"
        "这是一条由 seed 脚本生成的示例内容，用于界面联调。\n\n"
        f"{paragraphs}\n\n"
        "## 要点\n\n"
        "- 第一点\n"
        "- 第二点\n"
        "- 第三点\n\n"
        "> 引用块用来看排版效果。\n"
    )


class ContentItemFactory(factory.Factory[ContentItem]):
    """Builds an unsaved [ContentItem]; the async session does the insert."""

    class Meta:
        model = ContentItem

    content_type = ContentType.DISCUSSION
    board_id = None
    author_id = None
    column_id = None
    title = factory.LazyAttribute(lambda _: _fake.sentence(nb_words=8))
    excerpt = factory.LazyAttribute(lambda _: _fake.sentence(nb_words=14))
    summary = factory.LazyAttribute(lambda _: _fake.sentence(nb_words=14))
    content = factory.LazyAttribute(lambda o: _body(o.title))
    tags = factory.LazyFunction(
        lambda: json.dumps(["seed", "测试"], ensure_ascii=False)
    )
    lang = "zh-CN"
    status = ContentStatus.PUBLISHED
    is_featured = False
    view_count = factory.Sequence(lambda n: 40 + n * 7)
    like_count = factory.Sequence(lambda n: 5 + n)
    comment_count = factory.Sequence(lambda n: n % 6)


def _exists(title: str) -> Select[uuid.UUID]:
    return select(ContentItem.id).where(
        ContentItem.title == title, ContentItem.deleted_at.is_(None)
    )


async def _pick_or_create_board(db: AsyncSession) -> Board:
    board = await db.scalar(select(Board).order_by(Board.id).limit(1))
    if board is not None:
        return board
    board = Board(
        slug="seed-general",
        title="测试综合",
        description="seed 脚本自动创建的测试板块",
    )
    db.add(board)
    await db.flush()
    return board


async def _pick_or_create_column(db: AsyncSession, owner_id: object) -> Column:
    column = await db.scalar(
        select(Column)
        .where(Column.status == ColumnStatus.ACTIVE)
        .order_by(Column.created_at)
        .limit(1)
    )
    if column is not None:
        return column
    # Reuse the seed column even if it was deactivated, so the unique slug
    # cannot collide on a re-run.
    column = await db.scalar(select(Column).where(Column.slug == "seed-column"))
    if column is not None:
        return column
    column = Column(
        owner_id=owner_id,
        title="示例专栏",
        description="seed 脚本自动创建的示例专栏",
        slug="seed-column",
        author_name=_AUTHOR_NICKNAME,
        status=ColumnStatus.ACTIVE,
        tags="[]",
        badges="[]",
    )
    db.add(column)
    await db.flush()
    return column


async def seed_posts(db: AsyncSession) -> int:
    owner_id = await ensure_demo_user(
        username=_AUTHOR_USERNAME, nickname=_AUTHOR_NICKNAME
    )
    board = await _pick_or_create_board(db)
    column = await _pick_or_create_column(db, owner_id)

    now = datetime.datetime.now(datetime.UTC)
    created = 0

    for index in range(_DISCUSSION_COUNT):
        created_at = now - datetime.timedelta(hours=index * 3)
        item = ContentItemFactory.build(
            content_type=ContentType.DISCUSSION,
            board_id=board.id,
            author_id=owner_id,
            title=f"[seed] 讨论 {index:02d} {_fake.sentence(nb_words=8)}",
            is_featured=index % 4 == 0,
            published_at=created_at,
            created_at=created_at,
            updated_at=created_at,
        )
        if await db.scalar(_exists(item.title)) is not None:
            continue
        db.add(item)
        created += 1

    column_created = 0
    for index in range(_COLUMN_POST_COUNT):
        created_at = now - datetime.timedelta(hours=index * 6)
        item = ContentItemFactory.build(
            content_type=ContentType.COLUMN_POST,
            board_id=board.id,
            author_id=owner_id,
            column_id=column.id,
            title=f"[seed] 专栏 {index:02d} {_fake.sentence(nb_words=8)}",
            tags=json.dumps(["seed", "专栏"], ensure_ascii=False),
            is_featured=True,
            published_at=created_at,
            created_at=created_at,
            updated_at=created_at,
        )
        if await db.scalar(_exists(item.title)) is not None:
            continue
        db.add(item)
        column_created += 1
        created += 1

    if column_created:
        column.article_count = (column.article_count or 0) + column_created

    await db.commit()
    return created


async def main() -> None:
    db = await new_session()
    try:
        count = await seed_posts(db)
        print(f"OK: 新增 {count} 条示例内容")
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
