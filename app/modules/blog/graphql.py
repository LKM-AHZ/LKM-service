"""blog(博客 系列与数据库正文) 只读 GraphQL。复用 service;首版不引入用户态,is_starred 走 None。"""

import uuid
from typing import Any

import strawberry
from sqlalchemy.ext.asyncio import AsyncSession
from strawberry.types.info import Info

from app.contracts import ProfileInfo
from app.err import BizError
from app.modules.blog.errors import BlogErr
from app.modules.blog.schemas import (
    BlogCommentInfo,
    BlogSeriesDetail,
    BlogSeriesInfo,
)
from app.modules.blog.service import (
    get_file_content,
    get_series,
    list_comments,
    list_series,
)

# GraphQL 分页边界（同 content/columns 与 articles/graphql 口径）：pageSize 缺省时 service
# 会「不限量」整表拉取（公开字段，易被 DoS），page<=0 会产生负 offset 报错。夹紧后再下传。
_GRAPHQL_PAGE_SIZE = 20
_GRAPHQL_PAGE_MAX = 100

# 评论树最大展开深度（详见 _map_comment）
_MAX_COMMENT_DEPTH = 20


def _bounded_page_size(page_size: int | None) -> int:
    if page_size is None:
        return _GRAPHQL_PAGE_SIZE
    return max(1, min(page_size, _GRAPHQL_PAGE_MAX))


def _bounded_page(page: int) -> int:
    return max(1, page)


@strawberry.type
class GraphFileTreeNode:
    name: str
    type: str
    children: list["GraphFileTreeNode"] | None = None


@strawberry.type
class GraphSeriesCommentAuthor:
    id: strawberry.ID
    name: str | None


@strawberry.type
class GraphSeriesComment:
    id: strawberry.ID
    userId: strawberry.ID
    seriesId: strawberry.ID
    content: str
    parentId: strawberry.ID | None
    createdAt: str
    author: GraphSeriesCommentAuthor | None = None
    replies: list["GraphSeriesComment"] = strawberry.field(default_factory=list)


@strawberry.type
class GraphBlogSeries:
    id: strawberry.ID
    ownerId: strawberry.ID
    title: str
    description: str | None
    coverUrl: str | None
    slug: str
    status: str
    starCount: int
    isStarred: bool


@strawberry.type
class GraphBlogSeriesDetail(GraphBlogSeries):
    fileTree: list[GraphFileTreeNode] | None


@strawberry.type
class GraphSeriesPage:
    items: list[GraphBlogSeries]
    total: int
    page: int
    pages: int


@strawberry.type
class GraphFileContent:
    filepath: str
    content: str
    version: int


def _map_series(s: BlogSeriesInfo | BlogSeriesDetail) -> GraphBlogSeries:
    return GraphBlogSeries(
        id=strawberry.ID(str(s.id)),
        ownerId=strawberry.ID(str(s.owner_id)),
        title=s.title,
        description=s.description,
        coverUrl=s.cover_url,
        slug=s.slug,
        status=str(s.status.value) if hasattr(s.status, "value") else s.status,
        starCount=s.star_count,
        isStarred=s.is_starred,
    )


def _map_file_tree(nodes: list[dict[str, Any]]) -> list[GraphFileTreeNode]:
    return [
        GraphFileTreeNode(
            name=n["name"],
            type=n["type"],
            children=_map_file_tree(n["children"]) if n.get("children") else None,
        )
        for n in nodes
    ]


def _get_db(info: Info) -> AsyncSession:
    return info.context.db


def _comment_author(c: BlogCommentInfo) -> GraphSeriesCommentAuthor:
    """构造评论作者对象——**恒定非 None**（故返回类型不再标 Optional）。

    service 已批量填充 c.profile（ProfileInfo），直接复用，避免丢弃既有数据。profile 缺失
    （用户无资料/已注销）时只把 name 置空而仍带上 user_id：作者身份对前端可见（可跳转），
    比整块 author 置 null 更有用，故不做 None 分支。
    """
    p: ProfileInfo | None = c.profile
    name = p.nickname if (p and p.nickname) else ""
    return GraphSeriesCommentAuthor(id=strawberry.ID(str(c.user_id)), name=name or None)


def _map_comment(c: BlogCommentInfo, *, depth: int = 0) -> GraphSeriesComment:
    replies = (
        [_map_comment(r, depth=depth + 1) for r in c.replies]
        if depth < _MAX_COMMENT_DEPTH
        else []
    )
    return GraphSeriesComment(
        id=strawberry.ID(str(c.id)),
        userId=strawberry.ID(str(c.user_id)),
        seriesId=strawberry.ID(str(c.series_id)),
        content=c.content,
        parentId=strawberry.ID(str(c.parent_id)) if c.parent_id is not None else None,
        createdAt=c.created_at.isoformat(),
        author=_comment_author(c),
        replies=replies,
    )


@strawberry.type
class BlogQuery:
    @strawberry.field
    async def blogSeries(
        self, info: Info, page: int = 1, pageSize: int | None = None
    ) -> GraphSeriesPage:
        db = _get_db(info)
        page_data = await list_series(
            db,
            current_user_id=None,
            page=_bounded_page(page),
            limit=_bounded_page_size(pageSize),
        )
        return GraphSeriesPage(
            items=[_map_series(s) for s in page_data.items],
            total=page_data.total,
            page=page_data.page,
            pages=page_data.pages,
        )

    @strawberry.field
    async def blogSeriesDetail(
        self, info: Info, seriesId: strawberry.ID
    ) -> GraphBlogSeriesDetail | None:
        db = _get_db(info)
        try:
            s = await get_series(db, uuid.UUID(str(seriesId)), current_user_id=None)
        except BizError as e:
            if e.errcode != BlogErr.SERIES_NOT_FOUND:
                raise
            return None
        base = _map_series(s)
        tree: list[GraphFileTreeNode] | None = None
        if s.file_tree:
            tree = _map_file_tree(s.file_tree)
        return GraphBlogSeriesDetail(
            id=base.id,
            ownerId=base.ownerId,
            title=base.title,
            description=base.description,
            coverUrl=base.coverUrl,
            slug=base.slug,
            status=base.status,
            starCount=base.starCount,
            isStarred=base.isStarred,
            fileTree=tree,
        )

    @strawberry.field
    async def blogSeriesComments(
        self, info: Info, seriesId: strawberry.ID
    ) -> list[GraphSeriesComment]:
        db = _get_db(info)
        try:
            comments = await list_comments(db, uuid.UUID(str(seriesId)))
        except BizError as e:
            if e.errcode != BlogErr.SERIES_NOT_FOUND:
                raise
            return []
        # 树形已由 service 拼装到 top-level;service 返回顶层 roots(每条的 replies/已含 profile)。
        return [_map_comment(c) for c in comments]

    @strawberry.field
    async def blogFileContent(
        self, info: Info, seriesId: strawberry.ID, filepath: str
    ) -> GraphFileContent | None:
        db = _get_db(info)
        try:
            d = await get_file_content(db, uuid.UUID(str(seriesId)), filepath)
        except BizError as e:
            if e.errcode not in {BlogErr.SERIES_NOT_FOUND, BlogErr.FILE_NOT_FOUND}:
                raise
            return None
        return GraphFileContent(
            filepath=d["filepath"], content=d["content"], version=d["version"]
        )
