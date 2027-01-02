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


# ———————— 聚合计数 / 标签检索 / 榜单（SEARCH_BACKEND_GAPS.md 缺口 1/3/4/5 剩余）————————


async def _mk_tagged_item(
    db: AsyncSession,
    board_id: int,
    title: str,
    tags: list[str],
    *,
    uid: int | None = None,
    content_type: str = "discussion",
    slug: str | None = None,
) -> Any:
    return await create_item(
        db,
        uid,
        ContentItemCreate(
            board_id=board_id,
            title=title,
            content="正文",
            content_type=content_type,
            tags=tags,
            slug=slug,
        ),
    )


async def test_tag_search_strict_membership(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
):
    """标签检索是 JSON 数组严格成员匹配：正文/标题含关键词但无标签不算命中。"""
    uid = (await _au(auth_db, "tag_searcher")).id
    bid = await _make_board(db, "tag-b")
    tagged = await _mk_tagged_item(db, bid, "标题含人工智能", ["人工智能"], uid=uid)
    untagged = await _mk_tagged_item(db, bid, "人工智能正文没标签", [], uid=uid)
    await _mk_tagged_item(db, bid, "别的标签内容", ["机器学习"], uid=uid)

    from app.modules.search.service import tag_search

    page = await tag_search(db, "#人工智能")  # 前导 # 规范化掉
    ids = [h.id for h in page.items]
    assert tagged.id in ids
    assert untagged.id not in ids

    # content_type 可叠加过滤；不匹配的类型计数为 0
    page2 = await tag_search(db, "人工智能", content_type="article")
    assert page2.total == 0

    # 纯 "#"/空白标签 → 422
    from app.err import BizError
    from app.modules.search.errors import SearchErr

    with pytest.raises(BizError) as e:
        await tag_search(db, "##")
    assert e.value.errcode == SearchErr.INVALID_TAG


async def test_tag_stats_cooccurrence(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
):
    """标签统计：严格命中内容数 + 近期样本共现标签计数。"""
    uid = (await _au(auth_db, "tag_stat")).id
    bid = await _make_board(db, "tag-stat-b")
    await _mk_tagged_item(db, bid, "共现一", ["人工智能", "机器学习"], uid=uid)
    await _mk_tagged_item(db, bid, "共现二", ["人工智能", "机器学习"], uid=uid)
    await _mk_tagged_item(db, bid, "仅人工智能", ["人工智能"], uid=uid)

    from app.modules.search.service import tag_stats

    stats = await tag_stats(db, "人工智能")
    assert stats.tag == "人工智能"
    assert stats.content_count == 3
    related = {t.tag: t.count for t in stats.related_tags}
    assert related["机器学习"] == 2
    assert "人工智能" not in related  # 自身不进共现榜


async def test_search_counts_scopes(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
):
    """统一计数：content 按类型拆分 + 文件/板块/项目/专栏一次拿全。"""
    uid = (await _au(auth_db, "counter")).id
    await create_board_ex(
        db, BoardCreate(slug="count-b", title="量子计算板块", description=""), None
    )
    await _mk_project(db, uid, "量子计算项目")
    await _mk_column(db, uid, "量子计算专栏")
    b2 = await _make_board(db, "count-b2")
    await _mk_tagged_item(db, b2, "量子计算讨论一", [], uid=uid)
    await _mk_tagged_item(db, b2, "量子计算讨论二", [], uid=uid)
    await _mk_tagged_item(
        db, b2, "量子计算文章", [], uid=uid, content_type="article", slug="quantum-article"
    )

    from app.modules.search.service import search_counts

    counts = await search_counts(db, "量子计算")
    assert counts.content == 3
    assert counts.content_by_type == {"discussion": 2, "article": 1}
    assert counts.board == 1
    assert counts.project == 1
    assert counts.column == 1
    assert counts.library_file == 0


async def test_search_counts_rest(
    db: AsyncSession,
    auth_db: AsyncSession,
    auth_seam_realm: None,
    client: AsyncClient,
):
    """REST 形状：/search/counts 与 /search?tag=。"""
    uid = (await _au(auth_db, "counter_rest")).id
    bid = await _make_board(db, "count-rest")
    await _mk_tagged_item(db, bid, "计数目标讨论", ["量子"], uid=uid)

    r = await client.get("/api/v1/search/counts", params={"q": "计数目标"})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["content"] == 1
    assert data["content_by_type"] == {"discussion": 1}
    assert data["board"] == 0  # 板块标题不命中

    assert (await client.get("/api/v1/search/counts")).status_code == 422

    r2 = await client.get("/api/v1/search", params={"tag": "#量子"})
    assert r2.status_code == 200
    assert [i["title"] for i in r2.json()["data"]["items"]] == ["计数目标讨论"]
    # 两种路径都缺 → 422
    assert (await client.get("/api/v1/search")).status_code == 422


async def test_featured_columns_ranking(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
):
    """优秀专栏榜：关注数降序，归档专栏排除。"""
    uid = (await _au(auth_db, "col_rank")).id
    from app.modules.columns.column_models import ColumnStatus
    from app.modules.columns.models import Column
    from app.modules.search.service import featured_columns

    hot = await _mk_column(db, uid, "热门专栏")
    cold = await _mk_column(db, uid, "冷门专栏")
    archived = Column(
        owner_id=uid,
        title="归档专栏",
        description="",
        status=ColumnStatus.ARCHIVED,
        follower_count=999,
    )
    db.add(archived)
    await db.flush()

    hot_row = await db.get(Column, hot.id)
    cold_row = await db.get(Column, cold.id)
    assert hot_row is not None and cold_row is not None
    hot_row.follower_count = 100
    cold_row.follower_count = 5
    await db.flush()

    items = await featured_columns(db, limit=10)
    ids = [i.id for i in items]
    assert ids[0] == hot.id
    assert cold.id in ids
    assert archived.id not in ids


async def test_premium_ranking_and_window(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
):
    """精品榜：赞×2+评×3+浏览÷10，浏览量参与长尾质量；窗口可选。"""
    import datetime

    uid = (await _au(auth_db, "premium")).id
    bid = await _make_board(db, "premium-b")
    top = await _mk_tagged_item(db, bid, "精品第一名", [], uid=uid)
    mid = await _mk_tagged_item(db, bid, "精品第二名", [], uid=uid)
    stale = await _mk_tagged_item(db, bid, "过期精品", [], uid=uid)

    from app.modules.content.models import ContentItem
    from app.modules.search.service import premium_content

    for item_id, likes, views in [(top.id, 0, 1000), (mid.id, 3, 0), (stale.id, 5, 0)]:
        row = await db.get(ContentItem, item_id)
        assert row is not None
        row.like_count = likes
        row.view_count = views
    old = await db.get(ContentItem, stale.id)
    assert old is not None
    old.published_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=30)
    await db.flush()

    all_time = await premium_content(db, days=None)
    assert [i.id for i in all_time][:3] == [top.id, stale.id, mid.id]  # 100 > 10 > 6

    recent = await premium_content(db, days=7)
    ids = [i.id for i in recent]
    assert top.id in ids and mid.id in ids
    assert stale.id not in ids


async def test_active_people_ranking_and_block(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
):
    """活跃人员榜：窗口内发布与互动聚合；被 block 作者对观察者隐藏。"""
    uid_a = (await _au(auth_db, "active_a")).id
    uid_b = (await _au(auth_db, "active_b")).id
    viewer = await _au(auth_db, "active_viewer")
    bid = await _make_board(db, "active-b")

    await _mk_tagged_item(db, bid, "甲的一", [], uid=uid_a)
    await _mk_tagged_item(db, bid, "甲的二", [], uid=uid_a)
    await _mk_tagged_item(db, bid, "乙的一", [], uid=uid_b)

    # 甲的第二篇加 3 赞：engagement = 3*2 = 6，乙 = 1*2 = 2
    from sqlalchemy import select as sa_select

    from app.modules.content.models import ContentItem
    from app.modules.interaction.service import block_user
    from app.modules.search.service import active_people

    rows = (
        (
            await db.execute(
                sa_select(ContentItem).where(ContentItem.title == "甲的二")
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        row.like_count = 3
    await db.flush()

    people = await active_people(db, days=7)
    by_id = {p.account_id: p for p in people}
    assert by_id[uid_a].content_count == 2
    assert by_id[uid_a].engagement == 6
    assert by_id[uid_b].content_count == 1
    assert people[0].account_id == uid_a  # 6 > 2
    assert all(p.name for p in people)  # 展示名内联

    # 观察者 block 甲后，甲从其视角的榜上消失
    await block_user(db, viewer.id, uid_a)
    filtered = await active_people(db, days=7, viewer_id=viewer.id)
    assert uid_a not in {p.account_id for p in filtered}


async def test_recommendations_board_interest_and_fallback(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
):
    """兴趣推荐：关注板块内最新内容；无关注/匿名回落近 7 天精品口径。"""
    from app.modules.interaction.service import follow_board
    from app.modules.search.service import recommendations

    viewer = await _au(auth_db, "rec_viewer")
    uid = (await _au(auth_db, "rec_author")).id
    board_a = await _make_board(db, "rec-a")
    board_b = await _make_board(db, "rec-b")
    in_a = await _mk_tagged_item(db, board_a, "关注板块内容", [], uid=uid)
    in_b = await _mk_tagged_item(db, board_b, "未关注板块内容", [], uid=uid)

    await follow_board(db, viewer.id, board_a)
    items = await recommendations(db, viewer_id=viewer.id)
    ids = [i.id for i in items]
    assert in_a.id in ids
    assert in_b.id not in ids

    # 匿名回落：不因无关注而空窗
    anon = await recommendations(db)
    assert {i.id for i in anon} >= {in_a.id, in_b.id}


async def test_landing_endpoints_rest(
    db: AsyncSession,
    auth_db: AsyncSession,
    auth_seam_realm: None,
    client: AsyncClient,
):
    """榜单端点 REST 形状冒烟：featured-columns / premium / active-people / recommendations / tag-stats。"""
    uid = (await _au(auth_db, "landing")).id
    bid = await _make_board(db, "landing-b")
    await _mk_tagged_item(db, bid, "榜单冒烟内容", ["冒烟标签"], uid=uid)
    await _mk_column(db, uid, "榜单冒烟专栏")

    for path in [
        "/api/v1/search/featured-columns",
        "/api/v1/search/premium",
        "/api/v1/search/recommendations",
    ]:
        r = await client.get(path)
        assert r.status_code == 200
        items = r.json()["data"]
        assert isinstance(items, list) and len(items) >= 1
        assert {"id", "content_type", "title"} <= set(items[0])

    r = await client.get("/api/v1/search/active-people", params={"days": 7})
    assert r.status_code == 200
    people = r.json()["data"]
    assert isinstance(people, list)

    r = await client.get("/api/v1/search/tag-stats", params={"tag": "冒烟标签"})
    assert r.status_code == 200
    stats = r.json()["data"]
    assert stats["tag"] == "冒烟标签"
    assert stats["content_count"] == 1
    assert (await client.get("/api/v1/search/tag-stats", params={"tag": "#"})).status_code == 422


async def test_search_suggest_content_and_tags(
    db: AsyncSession, auth_db: AsyncSession, auth_seam_realm: None
):
    """搜索联想：普通词返回内容标题 + 标签候选；# 前缀只返回标签。"""
    uid = (await _au(auth_db, "suggester")).id
    bid = await _make_board(db, "suggest-b")
    await _mk_tagged_item(db, bid, "量子计算入门", ["量子计算", "入门指南"], uid=uid)
    await _mk_tagged_item(db, bid, "量子计算进阶", ["量子计算"], uid=uid)

    from app.modules.search.service import search_suggest

    mixed = await search_suggest(db, "量子", limit=8)
    kinds = {s.kind for s in mixed}
    assert "content" in kinds and "tag" in kinds
    texts = {s.text for s in mixed}
    assert "量子计算入门" in texts
    assert "量子计算" in texts  # 标签候选

    tags_only = await search_suggest(db, "#量子", limit=8)
    assert tags_only, "标签联想不应为空"
    assert all(s.kind == "tag" for s in tags_only)
    assert all(s.text.startswith("量子") for s in tags_only)

    # 空白词 → 422
    from app.err import BizError
    from app.modules.search.errors import SearchErr

    with pytest.raises(BizError) as e:
        await search_suggest(db, "   ")
    assert e.value.errcode == SearchErr.EMPTY_QUERY
