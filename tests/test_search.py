"""M6.9 搜索 P1：站内检索（PG FTS + pg_trgm）。

覆盖：
- 中文子串命中（trgm 路，ILIKE 兜底；simple 分词对中文无效是本项存在的理由）
- 英文词命中 + 生成列随写入自动维护（tsvector 路）
- LIKE 通配符转义（``%`` 不得命中全表——不转义时此用例即红）
- 仅已发布内容 / content_type 过滤 / 排序带 rank
- 空白词 422、缺 q 422（REST）
- 命中项字段（author_name 内联、摘要、计数）
- 迁移建出的索引/生成列确实存在于 schema（防回退）
"""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.err import BizError
from app.modules.content.boards.schemas import BoardCreate
from app.modules.content.boards.service import create_board_ex
from app.modules.content.models import ContentItem, ContentStatus
from app.modules.content.schemas import ContentItemCreate
from app.modules.content.service import create_item
from app.modules.files.models import FileStatus, LibraryFile
from app.modules.search.errors import SearchErr
from app.modules.search.service import search_items
from tests.conftest import AuthUser, auth_user_uid


async def _au(auth_db: AsyncSession, username: str = "searcher") -> AuthUser:
    return await auth_user_uid(
        auth_db,
        username=username,
        email=f"{username}@example.com",
        nickname=username,
        account_level="normal",
    )


async def _make_board(db: AsyncSession, slug: str = "search-b") -> int:
    return (
        await create_board_ex(
            db, BoardCreate(slug=slug, title=slug, description="d"), None
        )
    ).id


async def _make_item(
    db: AsyncSession,
    board_id: int,
    title: str,
    content: str = "正文",
    *,
    uid: int | None = None,
    status: str | None = None,
    content_type: str = "discussion",
) -> Any:
    item = await create_item(
        db,
        uid,
        ContentItemCreate(
            board_id=board_id,
            title=title,
            content=content,
            content_type=content_type,
        ),
    )
    if status is not None:
        obj = await db.get(ContentItem, item.id)
        assert obj is not None
        obj.status = status
        await db.flush()
    return item


async def test_chinese_substring_hits(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    """中文子串检索：``simple`` 分词下 FTS 无能为力，命中来自 trgm/ILIKE 路。"""
    uid = (await _au(auth_db)).id
    bid = await _make_board(db)
    await _make_item(db, bid, "机器学习入门指南", uid=uid)
    await _make_item(db, bid, "另一篇无关文章", uid=uid)

    page = await search_items(db, "机器")
    assert page.total == 1
    assert page.items[0].title == "机器学习入门指南"

    # 词内子串（非前缀）也应命中：'学习' 不在 '机器学习入门指南' 的开头
    page2 = await search_items(db, "学习")
    assert page2.total == 1


async def test_english_word_hits_and_vector_maintained(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    """英文词命中；并验证 tsvector 生成列在写入时由 PG 自动维护（非空且可匹配）。"""
    uid = (await _au(auth_db)).id
    bid = await _make_board(db)
    item = await _make_item(db, bid, "Machine Learning Guide", uid=uid)

    page = await search_items(db, "learning")
    assert page.total == 1

    matched = await db.scalar(
        text(
            "SELECT to_tsvector('simple', title) @@ plainto_tsquery('simple', :q) "
            "FROM content_items WHERE id = :iid"
        ).bindparams(q="learning", iid=item.id)
    )
    assert matched is True
    # 生成列确实物化到了行上（应用不写该列，由 PG 维护）
    assert (
        await db.scalar(
            text(
                "SELECT search_vector IS NOT NULL FROM content_items WHERE id = :i"
            ).bindparams(i=item.id)
        )
        is True
    )


async def test_like_wildcards_are_escaped(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    """``%`` / ``_`` 按字面处理：不转义时 ``%`` 会命中全表（此用例即红）。"""
    uid = (await _au(auth_db)).id
    bid = await _make_board(db)
    await _make_item(db, bid, "普通标题", uid=uid)

    assert (await search_items(db, "%")).total == 0
    assert (await search_items(db, "_")).total == 0
    assert (await search_items(db, "\\")).total == 0


async def test_only_published_and_type_filter(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    uid = (await _au(auth_db)).id
    bid = await _make_board(db)
    await _make_item(db, bid, "已发布的可检索内容", uid=uid)
    await _make_item(db, bid, "草稿可检索内容", uid=uid, status=ContentStatus.DRAFT)

    page = await search_items(db, "可检索内容")
    assert page.total == 1
    assert page.items[0].title == "已发布的可检索内容"

    # content_type 过滤（草稿已被状态过滤，这里验证类型轴）
    page2 = await search_items(db, "可检索内容", content_type="article")
    assert page2.total == 0


async def test_hit_fields_inline_author_and_counts(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    uid = (await _au(auth_db, "alice")).id
    bid = await _make_board(db)
    await _make_item(db, bid, "带作者的内容", uid=uid)

    page = await search_items(db, "带作者")
    hit = page.items[0]
    assert hit.author_id == uid
    assert hit.author_name == "alice"  # 经 auth.snapshot 读缝回填
    assert hit.board_id == bid
    assert hit.like_count == 0
    assert hit.created_at is not None


async def test_blank_query_rejected(db: AsyncSession) -> None:
    with pytest.raises(BizError) as e:
        await search_items(db, "   ")
    assert e.value.errcode == SearchErr.EMPTY_QUERY


async def test_search_endpoint_rest(
    db: AsyncSession,
    auth_db: AsyncSession,
    auth_seam_realm: None,
    client: AsyncClient,
) -> None:
    uid = (await _au(auth_db)).id
    bid = await _make_board(db)
    await _make_item(db, bid, "REST 检索目标", uid=uid)

    r = await client.get("/api/v1/search", params={"q": "检索目标"})
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0
    assert [i["title"] for i in body["data"]["items"]] == ["REST 检索目标"]

    # 缺 q → 422（Query(min_length=1)）
    assert (await client.get("/api/v1/search")).status_code == 422
    # 纯空白 → 422（模块自定义错误码）
    assert (await client.get("/api/v1/search", params={"q": "  "})).status_code == 422
    # 状态端点
    assert (await client.get("/api/v1/search/status")).status_code == 200


async def test_search_indexes_present(db: AsyncSession) -> None:
    """防回退：迁移/模型必须建出 tsvector GIN 与两个 trgm GIN 索引。"""
    rows = (
        await db.execute(
            text(
                "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = "
                "'content_items' AND (indexname LIKE '%\\_trgm' OR indexname = "
                "'ix_content_search_vector')"
            )
        )
    ).all()
    defs = {r.indexname: r.indexdef for r in rows}
    assert "ix_content_search_vector" in defs
    assert "gin" in defs["ix_content_search_vector"].lower()
    assert "ix_content_title_trgm" in defs
    assert "ix_content_content_trgm" in defs
    assert "gin_trgm_ops" in defs["ix_content_title_trgm"]


async def test_public_library_file_full_text_and_version_filter(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
) -> None:
    uid = (await _au(auth_db, "file_searcher")).id
    common = dict(
        uploader_id=uid,
        original_name="实验报告.pdf",
        mime_type="application/pdf",
        size=100,
        category_id="physics",
        description="实验",
        tags="[]",
        document_code="WL-SYBG-2024-901",
        extracted_text="量子纠缠测量",
    )
    first = LibraryFile(
        **common,
        stored_name="search-v1",
        version=1,
        status=FileStatus.APPROVED,
        classification="public",
    )
    second = LibraryFile(
        **common,
        stored_name="search-v2",
        version=2,
        status=FileStatus.APPROVED,
        classification="public",
    )
    secret = LibraryFile(
        **{**common, "document_code": "WL-SYBG-2024-902"},
        stored_name="search-secret",
        version=1,
        status=FileStatus.APPROVED,
        classification="confidential",
    )
    pending = LibraryFile(
        **{**common, "document_code": "WL-SYBG-2024-903"},
        stored_name="search-pending",
        version=1,
        status=FileStatus.PENDING,
        classification="public",
    )
    db.add_all([first, second, secret, pending])
    await db.flush()
    page = await search_items(db, "量子纠缠")
    assert [hit.id for hit in page.items] == [second.id]
    assert page.items[0].document_code == "WL-SYBG-2024-901"
    assert (await search_items(db, "量子纠缠", content_type="library_file")).total == 1


# ———————— 统一搜索的目录型范围（board/project/column）与热议榜单 ————————


async def _mk_project(
    db: AsyncSession,
    owner_id: Any,
    title: str,
    *,
    status: str = "active",
    tags: list[str] | None = None,
) -> Any:
    from app.modules.projects.models import Project

    row = Project(
        title=title,
        summary=f"{title}的摘要",
        description=f"{title}的描述",
        applicant_id=owner_id,
        status=status,
        tags=tags or [],
    )
    db.add(row)
    await db.flush()
    return row


async def _mk_column(db: AsyncSession, owner_id: Any, title: str) -> Any:
    from app.modules.columns.column_models import ColumnStatus
    from app.modules.columns.models import Column

    row = Column(
        owner_id=owner_id,
        title=title,
        description=f"{title}的简介",
        status=ColumnStatus.ACTIVE,
    )
    db.add(row)
    await db.flush()
    return row


@pytest.mark.parametrize("kind", ["board", "project", "column"])
async def test_directory_scope_hits(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None, kind: str
):
    """目录型范围（板块/项目/专栏）走服务端检索，命中并带目录展示字段。"""
    uid = (await _au(auth_db, f"dir_owner_{kind}")).id
    title = f"光刻机{kind}目录"
    if kind == "board":
        row = await create_board_ex(
            db, BoardCreate(slug=f"dir-{kind}", title=title, description="d"), None
        )
    elif kind == "project":
        row = await _mk_project(db, uid, title, tags=["光刻机"])
    else:
        row = await _mk_column(db, uid, title)

    page = await search_items(db, "光刻机", content_type=kind)

    assert page.total >= 1
    hit = next(h for h in page.items if h.id == row.id)
    assert hit.content_type == kind
    assert hit.title == title
    if kind == "board":
        assert hit.description == "d"
    else:
        assert hit.description.startswith(title)
    if kind == "project":
        assert hit.tags == ["光刻机"]
    if kind == "column":
        # author_name 为空时回填 owner 展示名（auth.snapshot 读缝）。
        assert hit.author_name == f"dir_owner_{kind}"
    # 目录型不在引擎索引内：命中必须来自 PG 分支（引擎命中回查后 content_type 会是
    # content/library_file），这里断言命中类型本身就是目录型即可证明走了新分支。


async def test_directory_scope_excludes_inactive(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
):
    """归档项目与非公开板块不进检索面（与列表口径同源）。"""
    uid = (await _au(auth_db, "dir_excl")).id
    await _mk_project(db, uid, "沉淀归档项目", status="archived")
    board = await create_board_ex(
        db, BoardCreate(slug="dir-hidden", title="沉淀隐藏板块", description=""), None
    )
    from app.modules.content.models import Board

    row = await db.get(Board, board.id)
    assert row is not None
    row.is_public = False
    await db.flush()

    assert (await search_items(db, "沉淀", content_type="project")).total == 0
    assert (await search_items(db, "沉淀", content_type="board")).total == 0


async def test_directory_title_ranks_above_description(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
):
    """标题命中的目录项排在仅描述命中的前面。"""
    await _au(auth_db, "dir_rank")
    hit_board = await create_board_ex(
        db, BoardCreate(slug="dir-rank-a", title="量子计算", description="其他"), None
    )
    await create_board_ex(
        db,
        BoardCreate(slug="dir-rank-b", title="别的板块", description="聊聊量子计算"),
        None,
    )

    page = await search_items(db, "量子计算", content_type="board")

    assert page.items[0].id == hit_board.id


async def test_hot_topics_ranking_and_window(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
):
    """热议榜：按 like×2+comment×3 服务端排序，窗口外内容排除。"""
    import datetime

    uid = (await _au(auth_db, "hot_author")).id
    board = await create_board_ex(
        db, BoardCreate(slug="hot-board", title="热议板块", description=""), None
    )
    top = await _make_item(db, board.id, "热议第一名", uid=uid)
    mid = await _make_item(db, board.id, "热议第二名", uid=uid)
    old = await _make_item(db, board.id, "过期热议", uid=uid)
    # _make_item 的 items 里 status 默认 published？直接校验并把过期条目挪出窗口。
    from app.modules.content.models import ContentItem

    for item_id, likes, comments in [(top.id, 5, 1), (mid.id, 2, 2)]:
        row = await db.get(ContentItem, item_id)
        assert row is not None
        row.like_count = likes
        row.comment_count = comments
    stale = await db.get(ContentItem, old.id)
    assert stale is not None
    stale.published_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=30)
    await db.flush()

    from app.modules.content.service import hot_topics

    items = await hot_topics(db, days=7, limit=10)

    ids = [i.id for i in items]
    assert ids[:2] == [top.id, mid.id]  # 5*2+1=11 > 2*2+2=6
    assert old.id not in ids
