"""search REST：站内检索（只读、匿名可访问）。

引擎由 ``LKM_SEARCH_ENGINE`` 择一：``pg``（P1，tsvector + pg_trgm）/ ``meilisearch``（P2）
/ ``opensearch``（P3）；后两者命中后回查 DB 权威回填，调用失败 fail-open 回落 PG
（见 ``search/service.py`` 模块 docstring）。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.common import ApiResp, ModuleStatus, PageData, PaginateDep, PaginateParams
from app.config import settings
from app.contracts import CurrentUser
from app.db.session import get_read_session
from app.err import BizError, respond
from app.modules.search.errors import SearchErr
from app.modules.search.schemas import (
    ActivePerson,
    SearchCounts,
    SearchHit,
    SearchSuggestion,
    TagStats,
)
from app.modules.search.service import (
    active_people,
    featured_columns,
    normalize_tag,
    premium_content,
    recommendations,
    search_counts,
    search_items,
    search_suggest,
    tag_search,
    tag_stats,
)
from app.modules.search.wire import (
    counts_to_wire,
    hits_to_wire,
    people_to_wire,
    suggestions_to_wire,
    tag_stats_to_wire,
    to_wire,
)
from app.ports.authz import get_optional_user
from app.wire import msgspec_ok

router = APIRouter(prefix="/search", tags=["search"])


@router.get("/status", response_model=ModuleStatus)
async def search_status() -> ModuleStatus:
    return ModuleStatus(
        module="search",
        status="implemented",
        responsibility=(
            "站内检索：已发布内容与审核公开文件（PG FTS + pg_trgm；内容可切外部引擎）、"
            "目录型范围（board/project/column）、标签检索与统计、聚合计数、"
            "榜单（热议/精品/优秀专栏/活跃人员/兴趣推荐）。"
        ),
        next_steps=[
            "OpenSearch 侧中文分词需集群插件（ik/smartcn），未装则用 standard 分析器",
            "检索结果缓存与 P1 索引调优按收益复评",
            "统一 /search 的引擎路未索引 board/project/column 文档：切外部引擎时"
            "目录型与标签检索继续走 PG（已在 service 注释说明）",
        ],
    )


@router.get("/suggest", response_model=ApiResp[list[SearchSuggestion]])
@respond
async def search_suggest_endpoint(
    q: Annotated[str, Query(min_length=1, max_length=50, description="输入前缀")],
    limit: Annotated[int, Query(ge=1, le=20)] = 8,
    db: AsyncSession = Depends(get_read_session),
) -> list[SearchSuggestion] | Response:
    """搜索联想：输入前缀 → 内容标题命中 + 标签候选（缺口 7，输入去抖后触发）。"""
    items = await search_suggest(db, q, limit=limit)
    if settings.read_msgspec_enabled:
        return msgspec_ok(suggestions_to_wire(items))
    return items


@router.get("/counts", response_model=ApiResp[SearchCounts])
@respond
async def search_counts_endpoint(
    q: Annotated[str, Query(min_length=1, max_length=200, description="检索词")],
    db: AsyncSession = Depends(get_read_session),
) -> SearchCounts | Response:
    """各范围命中数（九类切换条 counts）：content 按类型拆分 + 文件/板块/项目/专栏。"""
    counts = await search_counts(db, q)
    if settings.read_msgspec_enabled:
        return msgspec_ok(counts_to_wire(counts))
    return counts


@router.get("/tag-stats", response_model=ApiResp[TagStats])
@respond
async def search_tag_stats(
    tag: Annotated[str, Query(min_length=1, max_length=50, description="标签名")],
    db: AsyncSession = Depends(get_read_session),
) -> TagStats | Response:
    """标签统计：严格命中内容数 + 近期高频共现标签（缺口 3）。"""
    stats = await tag_stats(db, tag)
    if settings.read_msgspec_enabled:
        return msgspec_ok(tag_stats_to_wire(stats))
    return stats


@router.get("/featured-columns", response_model=ApiResp[list[SearchHit]])
@respond
async def search_featured_columns(
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
    db: AsyncSession = Depends(get_read_session),
    cur: CurrentUser | None = Depends(get_optional_user),
) -> list[SearchHit] | Response:
    """优秀专栏榜：关注数 → 点赞数 → 创建时间（缺口 5，服务端口径）。"""
    items = await featured_columns(db, limit=limit, viewer_id=cur.id if cur else None)
    if settings.read_msgspec_enabled:
        return msgspec_ok(hits_to_wire(items))
    return items


@router.get("/premium", response_model=ApiResp[list[SearchHit]])
@respond
async def search_premium(
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
    days: Annotated[int | None, Query(ge=1, le=365)] = None,
    db: AsyncSession = Depends(get_read_session),
    cur: CurrentUser | None = Depends(get_optional_user),
) -> list[SearchHit] | Response:
    """精品榜：赞×2+评×3+浏览÷10，全时段或近 ``days`` 天（缺口 5，服务端口径）。"""
    items = await premium_content(
        db, limit=limit, days=days, viewer_id=cur.id if cur else None
    )
    if settings.read_msgspec_enabled:
        return msgspec_ok(hits_to_wire(items))
    return items


@router.get("/active-people", response_model=ApiResp[list[ActivePerson]])
@respond
async def search_active_people(
    limit: Annotated[int, Query(ge=1, le=50)] = 5,
    days: Annotated[int, Query(ge=1, le=365)] = 7,
    db: AsyncSession = Depends(get_read_session),
    cur: CurrentUser | None = Depends(get_optional_user),
) -> list[ActivePerson] | Response:
    """活跃人员榜：窗口内作者发布与互动贡献聚合（缺口 5，服务端口径）。"""
    items = await active_people(
        db, limit=limit, days=days, viewer_id=cur.id if cur else None
    )
    if settings.read_msgspec_enabled:
        return msgspec_ok(people_to_wire(items))
    return items


@router.get("/recommendations", response_model=ApiResp[list[SearchHit]])
@respond
async def search_recommendations(
    limit: Annotated[int, Query(ge=1, le=50)] = 6,
    db: AsyncSession = Depends(get_read_session),
    cur: CurrentUser | None = Depends(get_optional_user),
) -> list[SearchHit] | Response:
    """兴趣推荐：关注板块内最新已发布内容；无关注/匿名回落近 7 天精品榜（缺口 5）。"""
    items = await recommendations(db, limit=limit, viewer_id=cur.id if cur else None)
    if settings.read_msgspec_enabled:
        return msgspec_ok(hits_to_wire(items))
    return items


@router.get("", response_model=ApiResp[PageData[SearchHit]])
@respond
async def search(
    q: Annotated[str | None, Query(max_length=200, description="检索词（与 tag 二选一）")] = None,
    tag: Annotated[
        str | None, Query(max_length=50, description="标签名（q 与 tag 二选一，tag 优先）")
    ] = None,
    content_type: Annotated[str | None, Query(max_length=20)] = None,
    pag: PaginateParams = Depends(PaginateDep()),
    db: AsyncSession = Depends(get_read_session),
    cur: CurrentUser | None = Depends(get_optional_user),
) -> PageData[SearchHit] | Response:
    """检索端点（B6c 扩面；缺口 3 增标签分支）。

    ``q`` 与 ``tag`` 二选一：``tag`` 给出时走严格标签成员匹配（``q`` 忽略）；
    两者都缺或纯空白抛 422。``response_model`` 仅用于 OpenAPI 文档：开启
    ``read_msgspec_enabled`` 时返回已用 msgspec 预编码的 ``Response``（FastAPI 对
    Response 实例直接透传），关闭时返回 Pydantic 走既有路径。两条路径 JSON 等价由
    ``tests/test_read_msgspec.py`` 的参数化用例守。
    """
    norm_tag = normalize_tag(tag) if tag is not None else None
    term = (q or "").strip()
    if norm_tag:
        page = await tag_search(
            db,
            norm_tag,
            page=pag.page,
            limit=pag.limit,
            content_type=content_type,
            viewer_id=cur.id if cur is not None else None,
        )
    else:
        if not term:
            raise BizError(SearchErr.EMPTY_QUERY)
        page = await search_items(
            db,
            term,
            page=pag.page,
            limit=pag.limit,
            content_type=content_type,
            viewer_id=cur.id if cur is not None else None,
        )
    if settings.read_msgspec_enabled:
        return msgspec_ok(to_wire(page), headers={"X-Total": str(page.total)})
    return page
