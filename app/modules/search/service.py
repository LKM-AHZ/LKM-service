"""站内检索（M6.9 P1 = PG FTS + pg_trgm；B2 起可切外部引擎）。

**读路径引擎择一**（``settings.search_engine``）：

- ``pg``（默认）：两条 PG 路互补——**tsvector 路**走 ``content_items.search_vector`` 生成列
  （``simple`` 分词）配 GIN，对英文/数字词做词法匹配并给 ``ts_rank`` 相关度；**pg_trgm 路**
  走 ``ILIKE '%词%'`` 子串匹配（中文在 ``simple`` 分词下只成一个 lexeme，中文子串实际靠
  这一路）。已知限制：trigram 需 ≥3 字符，**2 字中文词**退化为全表扫描（结果仍正确）。
- ``meilisearch`` / ``opensearch``：内容与文件统一交给引擎检索（含 ``content_type`` 为空的
  默认检索），命中 id 后**一律回查 DB 权威回填**——索引可能滞后（行已软删/下架/被新版本
  取代），故出参与 PG 路径同源口径。引擎调用失败 **fail-open 回落 PG**（记
  ``search_engine_fallback_total``），保证检索面不因外部组件抖动而不可用。

仅暴露已发布内容（``status=published``），匿名可读，与内容列表口径一致。

跨模块只读内容表：与 interaction/feed 同款取法（auth.snapshot 读缝留在本层；content.models
的 import 缝随查询表达式下沉到 ``search/repository.py``），已在 pyproject 的 import-linter
契约中精确豁免——**本文件不得 import content.models**（否则破坏该契约）。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from app.common import PageData, paginate_offset, paginate_pages, parse_tags
from app.db.repository import DbSession
from app.err import BizError
from app.metrics import search_engine_fallback_total
from app.modules.search.engines.base import SearchEngine
from app.modules.search.engines.factory import get_engine
from app.modules.search.errors import SearchErr
from app.modules.search.repository import SearchRepository
from app.modules.search.schemas import (
    ActivePerson,
    SearchCounts,
    SearchHit,
    SearchSuggestion,
    TagCount,
    TagStats,
)
from app.ports import interaction as interaction_port
from app.ports.snapshot import get_user_display_names as _author_map

logger = logging.getLogger(__name__)


def _to_hit(item: Any, names: dict[uuid.UUID, str]) -> SearchHit:
    """内容行 → 检索命中项（PG 路径与引擎回填路径共用，口径只有这一处）。

    参数不注解 ``ContentItem``：本文件受 import-linter 契约约束不得 import content.models
    （见模块 docstring），行对象按属性鸭子类型使用。
    """
    return SearchHit(
        id=item.id,
        content_type=item.content_type,
        board_id=item.board_id,
        title=item.title,
        excerpt=item.excerpt or "",
        slug=item.slug,
        author_id=item.author_id,
        author_name=(
            names.get(item.author_id, "") if item.author_id else (item.publisher or "")
        ),
        like_count=item.like_count,
        comment_count=item.comment_count,
        view_count=item.view_count,
        published_at=item.published_at,
        created_at=item.created_at,
    )


def _file_hit(item: Any, names: dict[uuid.UUID, str]) -> SearchHit:
    return SearchHit(
        id=item.id,
        content_type="library_file",
        board_id=None,
        title=item.original_name,
        excerpt=item.description,
        author_id=item.uploader_id,
        author_name=names.get(item.uploader_id, ""),
        like_count=0,
        comment_count=0,
        view_count=item.view_count,
        created_at=item.created_at,
        document_code=item.document_code,
        version=item.version,
        project_id=item.project_id,
    )


#: 目录型检索范围：板块 / 项目 / 专栏。这些类型不在引擎索引内（引擎只索引
#: 内容与文件），命中一律走 PG 检索分支；可见性口径由各域检索投影保证。
_DIRECTORY_TYPES = {"board", "project", "column"}


def _directory_hit(kind: str, row: Any, names: dict[uuid.UUID, str]) -> SearchHit:
    """目录行 → 检索命中项。owner/作者统一落 ``author_id``，使 block/mute 过滤同样生效。"""
    if kind == "board":
        owner_id = row.owner_id
        return SearchHit(
            id=row.id,
            content_type="board",
            board_id=None,
            title=row.title,
            excerpt=row.description or "",
            slug=row.slug,
            author_id=owner_id,
            author_name=names.get(owner_id, "") if owner_id else "",
            like_count=0,
            comment_count=0,
            view_count=0,
            created_at=row.created_at,
            description=row.description or "",
        )
    if kind == "project":
        owner_id = row.applicant_id
        return SearchHit(
            id=row.id,
            content_type="project",
            board_id=row.board_id,
            title=row.title,
            excerpt=row.summary or row.description or "",
            author_id=owner_id,
            author_name=names.get(owner_id, "") if owner_id else "",
            like_count=0,
            comment_count=0,
            view_count=0,
            created_at=row.created_at,
            description=row.description or "",
            tags=list(row.tags or []),
            progress=row.progress,
        )
    author_id = row.owner_id
    return SearchHit(
        id=row.id,
        content_type="column",
        board_id=row.board_id,
        title=row.title,
        excerpt=row.description or "",
        slug=row.slug,
        author_id=author_id,
        author_name=row.author_name or (names.get(author_id, "") if author_id else ""),
        like_count=row.like_count,
        comment_count=0,
        view_count=0,
        created_at=row.created_at,
        description=row.description or "",
        tags=parse_tags(row.tags),
        article_count=row.article_count,
        follower_count=row.follower_count,
    )


async def _directory_hits(
    db: DbSession,
    term: str,
    *,
    page: int,
    limit: int,
    content_type: str,
) -> PageData[SearchHit]:
    """目录型（board/project/column）检索：PG 路径，无外部引擎参与。"""
    repo = SearchRepository(db)
    total, ids = await repo.search_directory(
        term=term,
        kind=content_type,
        offset=paginate_offset(page, limit),
        limit=limit,
    )
    rows = await repo.directory_rows_by_ids(content_type, ids)
    row_map = {row.id: row for row in rows}
    names = await _author_map(
        db,
        [
            owner
            for row in rows
            if (owner := row.owner_id if content_type != "project" else row.applicant_id)
            is not None
        ],
    )
    hits = [_directory_hit(content_type, row_map[i], names) for i in ids if i in row_map]
    return PageData(
        items=hits, total=total, page=page, pages=paginate_pages(total, limit)
    )


async def _pg_hits(
    db: DbSession,
    term: str,
    *,
    page: int,
    limit: int,
    content_type: str | None,
) -> PageData[SearchHit]:
    repo = SearchRepository(db)
    if content_type is None or content_type == "library_file":
        total, ordered_ids = await repo.search_with_files(
            term=term,
            offset=paginate_offset(page, limit),
            limit=limit,
            content_type=content_type,
        )
        content_ids = [i for i, source in ordered_ids if source == "content"]
        file_ids = [i for i, source in ordered_ids if source == "library_file"]
        content_rows = await repo.list_published_by_ids(content_ids)
        file_rows = await repo.public_files_by_ids(file_ids)
        content_map = {row.id: row for row in content_rows}
        file_map = {row.id: row for row in file_rows}
        names = await _author_map(
            db,
            [row.author_id for row in content_rows if row.author_id]
            + [row.uploader_id for row in file_rows],
        )
        hits = [
            _to_hit(content_map[i], names)
            if source == "content"
            else _file_hit(file_map[i], names)
            for i, source in ordered_ids
            if (i in content_map if source == "content" else i in file_map)
        ]
        return PageData(
            items=hits, total=total, page=page, pages=paginate_pages(total, limit)
        )
    total = await repo.count_matching(term=term, content_type=content_type)
    items = await repo.list_matching(
        term=term,
        content_type=content_type,
        offset=paginate_offset(page, limit),
        limit=limit,
    )
    names = await _author_map(db, [i.author_id for i in items if i.author_id])
    return PageData(
        items=[_to_hit(i, names) for i in items],
        total=total,
        page=page,
        pages=paginate_pages(total, limit),
    )


async def _engine_hits(
    db: DbSession,
    engine: SearchEngine,
    term: str,
    *,
    page: int,
    limit: int,
    content_type: str | None,
) -> PageData[SearchHit]:
    ids, total = await engine.search_ids(
        term,
        content_type=content_type,
        offset=paginate_offset(page, limit),
        limit=limit,
    )
    parsed: list[uuid.UUID] = []
    for raw in ids:
        try:
            parsed.append(uuid.UUID(str(raw)))
        except ValueError:
            logger.warning("引擎返回非 uuid 命中，跳过 id=%r", raw)

    repo = SearchRepository(db)
    content_rows = await repo.list_published_by_ids(parsed)
    file_rows = await repo.public_files_by_ids(parsed)
    content_map = {r.id: r for r in content_rows}
    file_map = {r.id: r for r in file_rows}
    names = await _author_map(
        db,
        [r.author_id for r in content_rows if r.author_id]
        + [r.uploader_id for r in file_rows],
    )
    return PageData(
        items=[
            # 保持引擎的相关度顺序；被 DB 口径过滤掉的（已软删/下架/草稿/旧版本/机密
            # 文件）自然缺席，索引滞后不会绕过可见性判定。
            _to_hit(content_map[i], names)
            if i in content_map
            else _file_hit(file_map[i], names)
            for i in parsed
            if i in content_map or i in file_map
        ],
        total=total,
        page=page,
        pages=paginate_pages(total, limit),
    )


def _filter_hidden(
    page: PageData[SearchHit], hidden: set[uuid.UUID]
) -> PageData[SearchHit]:
    """剔除被 block/mute 作者的命中。

    ``total`` 仍是引擎/DB 的原始计数（近似值）——跨页补位需要重扫，收益不抵复杂度；
    约束是「不返回被屏蔽项」，列表本身准确。
    """
    if not hidden:
        return page
    items = [hit for hit in page.items if hit.author_id not in hidden]
    if len(items) == len(page.items):
        return page
    return PageData(items=items, total=page.total, page=page.page, pages=page.pages)


async def search_items(
    db: DbSession,
    q: str,
    page: int = 1,
    limit: int = 20,
    content_type: str | None = None,
    viewer_id: uuid.UUID | None = None,
) -> PageData[SearchHit]:
    """检索已发布内容。空白词抛 422（Query(min_length=1) 拦不住纯空格）。

    ``viewer_id`` 非空时过滤其 block（双向）/ mute（单向）作者的命中；匿名不过滤。
    """
    term = q.strip()
    if not term:
        raise BizError(SearchErr.EMPTY_QUERY)

    hidden: set[uuid.UUID] = set()
    if viewer_id is not None:
        hidden = set(await interaction_port.get_hidden_author_ids(db, viewer_id))

    if content_type in _DIRECTORY_TYPES:
        # 目录型不在引擎索引内，直接走 DB 检索分支。
        return _filter_hidden(
            await _directory_hits(
                db, term, page=page, limit=limit, content_type=content_type
            ),
            hidden,
        )

    engine = get_engine()
    if engine is not None:
        try:
            # 内容与文件都走引擎；回填时按 DB 审核/密级/版本口径实时过滤，
            # 索引滞后不能绕过可见性判定。
            return _filter_hidden(
                await _engine_hits(
                    db, engine, term, page=page, limit=limit, content_type=content_type
                ),
                hidden,
            )
        except Exception:
            search_engine_fallback_total.labels(engine.name).inc()
            logger.exception("外部检索失败，回落 PG 检索 engine=%s", engine.name)

    return _filter_hidden(
        await _pg_hits(db, term, page=page, limit=limit, content_type=content_type),
        hidden,
    )


# ———————— 聚合计数 / 标签检索 / 榜单（SEARCH_BACKEND_GAPS.md 缺口 1/3/4/5 剩余）——————


def normalize_tag(tag: str) -> str:
    """标签规范化：去首尾空白与前导 ``#``（``#人工智能`` 与 ``人工智能`` 同一口径）。"""
    return tag.strip().lstrip("#").strip()


def _filter_hidden_list(
    items: list[Any], hidden: set[uuid.UUID]
) -> list[Any]:
    """榜单形列表的 block/mute 过滤（与 :func:`_filter_hidden` 同口径，不分页）。"""
    if not hidden:
        return items
    return [item for item in items if getattr(item, "author_id", None) not in hidden]


async def _hidden_for(db: DbSession, viewer_id: uuid.UUID | None) -> set[uuid.UUID]:
    if viewer_id is None:
        return set()
    return set(await interaction_port.get_hidden_author_ids(db, viewer_id))


async def search_counts(
    db: DbSession,
    q: str,
) -> SearchCounts:
    """统一搜索计数（缺口 4）：一次请求返回各范围命中数，供九类切换条展示。

    计数是**近似口径**：不含 block/mute 过滤（与 ``total`` 的处理一致），也不含
    账号/聊天信息（各自是独立域，消息还会话内私有——前端沿用既有入口）。
    """
    term = q.strip()
    if not term:
        raise BizError(SearchErr.EMPTY_QUERY)
    repo = SearchRepository(db)
    by_type = await repo.content_type_counts(term)
    return SearchCounts(
        content=sum(by_type.values()),
        content_by_type=by_type,
        library_file=await repo.count_files_matching(term),
        board=await repo.count_board_matching(term),
        project=await repo.count_project_matching(term),
        column=await repo.count_column_matching(term),
    )


async def tag_search(
    db: DbSession,
    tag: str,
    *,
    page: int = 1,
    limit: int = 20,
    content_type: str | None = None,
    viewer_id: uuid.UUID | None = None,
) -> PageData[SearchHit]:
    """标签检索（缺口 3）：``tags`` JSON 数组的严格成员匹配，非子串命中。

    排序按互动热度（赞×2+评×3），再发布时间倒序；``content_type`` 可叠加过滤。
    标签检索只覆盖内容域——文件/目录型没有标签语义，不进此分支。
    """
    norm = normalize_tag(tag)
    if not norm:
        raise BizError(SearchErr.INVALID_TAG)
    repo = SearchRepository(db)
    total = await repo.count_by_tag(tag=norm, content_type=content_type)
    rows = await repo.list_by_tag(
        tag=norm,
        content_type=content_type,
        offset=paginate_offset(page, limit),
        limit=limit,
    )
    names = await _author_map(db, [r.author_id for r in rows if r.author_id])
    hits = [_to_hit(r, names) for r in rows]
    hidden = await _hidden_for(db, viewer_id)
    hits = _filter_hidden_list(hits, hidden)
    return PageData(items=hits, total=total, page=page, pages=paginate_pages(total, limit))


async def tag_stats(db: DbSession, tag: str) -> TagStats:
    """标签统计（缺口 3）：严格命中内容数 + 近期样本里的高频共现标签。

    共现样本取最近 500 条有界集合——全表聚合的代价不抵实时性收益。
    """
    norm = normalize_tag(tag)
    if not norm:
        raise BizError(SearchErr.INVALID_TAG)
    repo = SearchRepository(db)
    content_count = await repo.count_by_tag(tag=norm, content_type=None)
    sample = await repo.tag_cooccurrence(tag=norm, sample_limit=500)
    counts: dict[str, int] = {}
    for raw in sample:
        for item in parse_tags(raw):
            if item != norm:
                counts[item] = counts.get(item, 0) + 1
    related = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    return TagStats(
        tag=norm,
        content_count=content_count,
        related_tags=[TagCount(tag=t, count=c) for t, c in related],
    )


async def featured_columns(
    db: DbSession,
    *,
    limit: int = 10,
    viewer_id: uuid.UUID | None = None,
) -> list[SearchHit]:
    """优秀专栏榜（缺口 5）：关注数 → 点赞数 → 创建时间，活跃专栏一窗。"""
    repo = SearchRepository(db)
    rows = await repo.featured_column_rows(limit=limit)
    names = await _author_map(db, [r.owner_id for r in rows if r.owner_id])
    hits = [_directory_hit("column", r, names) for r in rows]
    hidden = await _hidden_for(db, viewer_id)
    return _filter_hidden_list(hits, hidden)


async def premium_content(
    db: DbSession,
    *,
    limit: int = 10,
    days: int | None = None,
    viewer_id: uuid.UUID | None = None,
) -> list[SearchHit]:
    """精品榜（缺口 5）：赞×2+评×3+浏览÷10，全时段（可选窗口）。

    与热议榜互补：热议看窗口内的短期互动热度，精品榜叠加浏览量看长尾质量。
    """
    repo = SearchRepository(db)
    rows = await repo.premium_rows(days=days, limit=limit)
    names = await _author_map(db, [r.author_id for r in rows if r.author_id])
    hits = [_to_hit(r, names) for r in rows]
    hidden = await _hidden_for(db, viewer_id)
    return _filter_hidden_list(hits, hidden)


async def active_people(
    db: DbSession,
    *,
    limit: int = 5,
    days: int = 7,
    viewer_id: uuid.UUID | None = None,
) -> list[ActivePerson]:
    """活跃人员榜（缺口 5）：窗口内已发布内容按作者聚合，互动分降序。"""
    repo = SearchRepository(db)
    rows = await repo.active_authors(days=days, limit=limit)
    names = await _author_map(db, [r.author_id for r in rows if r.author_id])
    hidden = await _hidden_for(db, viewer_id)
    out = [
        ActivePerson(
            account_id=r.author_id,
            name=names.get(r.author_id, ""),
            content_count=int(r.content_count),
            engagement=int(r.engagement or 0),
        )
        for r in rows
        if r.author_id not in hidden
    ]
    return out


async def recommendations(
    db: DbSession,
    *,
    limit: int = 6,
    viewer_id: uuid.UUID | None = None,
) -> list[SearchHit]:
    """兴趣推荐（缺口 5）：登录用户取关注板块内最新已发布内容。

    无关注板块或匿名访问时回落到近 7 天精品榜口径——保证推荐位永远有内容，
    不在前端拼固定兜底词。
    """
    repo = SearchRepository(db)
    board_ids: list[uuid.UUID] = []
    if viewer_id is not None:
        board_ids = list(await interaction_port.get_followed_board_ids(db, viewer_id))
    if board_ids:
        rows = await repo.recommend_rows(board_ids=board_ids, limit=limit)
    else:
        rows = await repo.premium_rows(days=7, limit=limit)
    names = await _author_map(db, [r.author_id for r in rows if r.author_id])
    hits = [_to_hit(r, names) for r in rows]
    hidden = await _hidden_for(db, viewer_id)
    return _filter_hidden_list(hits, hidden)


async def search_suggest(
    db: DbSession,
    q: str,
    *,
    limit: int = 8,
) -> list[SearchSuggestion]:
    """搜索联想（缺口 7）：按输入前缀返回内容标题与标签候选。

    - ``q`` 不带 ``#``：前一半是内容标题命中（复用 PG 检索排序），后一半是标签前缀；
    - ``q`` 以 ``#`` 开头：只返回标签前缀候选（``#人工智能`` 与 ``人工智能`` 同口径）；
    - 标签候选来自近期已发布内容的 tags 样本（500 条有界集合），按出现次数排序。

    空白词抛 422（与主检索一致）；调用方在输入去抖后触发。
    """
    term = q.strip()
    if not term:
        raise BizError(SearchErr.EMPTY_QUERY)
    tag_only = term.startswith("#")
    norm = normalize_tag(term)
    if not norm:
        return []
    repo = SearchRepository(db)
    out: list[SearchSuggestion] = []
    if not tag_only:
        rows = await repo.list_matching(
            term=term, content_type=None, offset=0, limit=max(1, limit // 2)
        )
        out.extend(
            SearchSuggestion(
                kind="content",
                text=row.title,
                hint=row.content_type,
                content_id=row.id,
            )
            for row in rows
        )
    # 标签候选：近期样本前缀匹配，按出现次数排序；样本解析在 Python 侧（有界）。
    lowered = norm.lower()
    counts: dict[str, int] = {}
    for raw in await repo.recent_tag_samples(limit=500):
        for tag in parse_tags(raw):
            if tag.lower().startswith(lowered):
                counts[tag] = counts.get(tag, 0) + 1
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    for tag, count in ordered[: max(1, limit - len(out))]:
        out.append(
            SearchSuggestion(
                kind="tag",
                text=tag,
                hint=f"{count} 条相关内容",
            )
        )
    return out[:limit]
