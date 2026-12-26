import hashlib
import uuid
from typing import Any

from app.common import PageData, paginate_offset, paginate_pages
from app.contracts import ProfileInfo, profile_info_from_snap
from app.db.base import now_iso
from app.db.repo import get_or_raise
from app.db.repository import DbSession
from app.err import BizError, CommonErr
from app.modules.blog.errors import BlogErr
from app.modules.blog.frontmatter import parse_frontmatter
from app.modules.blog.models import (
    BlogComment,
    BlogContent,
    BlogContentRevision,
    BlogSeries,
)
from app.modules.blog.repository import (
    BlogCommentRepository,
    BlogContentRepository,
    BlogRevisionRepository,
    BlogSeriesRepository,
    BlogStarRepository,
)
from app.modules.blog.schemas import (
    BlogCommentCreate,
    BlogCommentInfo,
    BlogFileInfo,
    BlogRevisionDetail,
    BlogRevisionInfo,
    BlogSeriesCreate,
    BlogSeriesDetail,
    BlogSeriesInfo,
    BlogSeriesUpdate,
    BlogStarStatus,
)
from app.ports import content as content_port
from app.ports.snapshot import get_user_snapshot, get_user_snapshot_batch

# ---- private converters ----


def _series_to_info(
    s: BlogSeries, star_count: int = 0, is_starred: bool = False
) -> BlogSeriesInfo:
    return BlogSeriesInfo.model_validate(s).model_copy(
        update={"star_count": star_count, "is_starred": is_starred}
    )


def _comment_to_info(
    c: BlogComment, profile: ProfileInfo | None = None
) -> BlogCommentInfo:
    return BlogCommentInfo.model_validate(c).model_copy(update={"profile": profile})


# ---- star helpers ----


async def _star_count(db: DbSession, series_id: uuid.UUID) -> int:
    return await BlogStarRepository(db).count_for(series_id)


async def _is_starred(db: DbSession, series_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    star = await BlogStarRepository(db).get_one_star(
        series_id=series_id, user_id=user_id
    )
    return star is not None


async def _star_counts(
    db: DbSession, series_ids: list[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """批量统计多个系列的 star 数量，避免逐条查询的 N+1。"""
    return await BlogStarRepository(db).counts_for(series_ids)


async def _starred_ids(
    db: DbSession, series_ids: list[uuid.UUID], user_id: uuid.UUID
) -> set[uuid.UUID]:
    """批量查当前用户 star 了哪些系列，避免逐条查询的 N+1。"""
    return await BlogStarRepository(db).starred_ids(series_ids, user_id)


async def _get_profile(db: DbSession, user_id: uuid.UUID) -> ProfileInfo | None:
    """评论作者 ProfileInfo，经 auth 读缝取（M3.A残项：不再直读 Profile）。"""
    snap = await get_user_snapshot(db, user_id=user_id)
    if snap is None:
        return None
    return profile_info_from_snap(snap)


async def _get_profiles(
    db: DbSession, user_ids: set[uuid.UUID]
) -> dict[uuid.UUID, ProfileInfo | None]:
    """批量取评论作者 ProfileInfo（经 auth 批量读缝一次查齐，避免逐条补 profile 的散读）。"""
    snaps = await get_user_snapshot_batch(db, user_ids=list(user_ids))
    return {uid: profile_info_from_snap(snaps[uid]) for uid in snaps}


def _sha3(content: str) -> str:
    """计算正文 sha3-256 指纹，用于内容变更检测。"""
    return hashlib.sha3_256(content.encode("utf-8")).hexdigest()


# 文件树中间节点：name → 子树或文件标记。
_FileTreeNode = dict[str, "_FileTreeNode | str"]


def _paths_to_file_tree(paths: list[str]) -> list[dict[str, Any]]:
    """由数据库路径构造文件树，保留现有 tree/blob 接口形状。"""
    root: _FileTreeNode = {}

    def _ensure(node: _FileTreeNode, parts: list[str]) -> None:
        if not parts:
            return
        name, rest = parts[0], parts[1:]
        cur = node.get(name)
        if not isinstance(cur, dict):
            cur = {}
            node[name] = cur
        if not rest:
            node[name] = "__BLOB__"
        else:
            _ensure(cur, rest)

    for p in paths:
        _ensure(root, p.strip("/").split("/"))

    def _to_list(node: _FileTreeNode) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for name in sorted(node):
            val = node[name]
            if isinstance(val, dict):
                result.append(
                    {
                        "name": name,
                        "type": "tree",
                        "children": _to_list(val),
                    }
                )
            else:
                result.append({"name": name, "type": "blob"})
        return result

    return _to_list(root)


async def _get_content_row(
    db: DbSession, series_id: uuid.UUID, filepath: str
) -> BlogContent:
    row = await BlogContentRepository(db).get_row(series_id, filepath)
    if row is None:
        raise BizError(BlogErr.FILE_NOT_FOUND, f"File not found: {filepath}")
    return row


# ---- series CRUD ----


async def create_series(
    db: DbSession, user_id: uuid.UUID, info: BlogSeriesCreate
) -> BlogSeriesInfo:
    repo = BlogSeriesRepository(db)
    slug = info.slug or uuid.uuid4().hex
    if await repo.get_by_slug(slug):
        raise BizError(BlogErr.SLUG_TAKEN)
    series = await repo.create(
        owner_id=user_id,
        title=info.title,
        description=info.description,
        cover_url=info.cover_url,
        slug=slug,
    )
    return _series_to_info(series)


async def list_series(
    db: DbSession,
    current_user_id: uuid.UUID | None = None,
    page: int = 1,
    limit: int | None = None,
) -> PageData[BlogSeriesInfo]:
    """
    系列列表，统一返回 ``PageData``。不传 ``limit`` 时返回全部（page 恒为 1，pages 视总数），
    传了则在 SQL 层分页，避免大数据量时整表拉取。
    """
    repo = BlogSeriesRepository(db)
    total = await repo.count()
    items = await repo.list_page(
        offset=paginate_offset(page, limit) if limit is not None else None,
        limit=limit,
    )
    ids = [s.id for s in items]
    counts = await _star_counts(db, ids)
    starred_ids = (
        await _starred_ids(db, ids, current_user_id)
        if current_user_id
        else set[uuid.UUID]()
    )
    return PageData(
        items=[
            _series_to_info(
                s, star_count=counts.get(s.id, 0), is_starred=s.id in starred_ids
            )
            for s in items
        ],
        total=total,
        page=page,
        pages=paginate_pages(total, limit) if limit else (1 if total else 0),
    )


async def get_series(
    db: DbSession, series_id: uuid.UUID, current_user_id: uuid.UUID | None = None
) -> BlogSeriesDetail:
    series = await get_or_raise(
        db,
        BlogSeries,
        BlogErr.SERIES_NOT_FOUND,
        BlogSeries.id == series_id,
    )

    sc = await _star_count(db, series_id)
    starred = (
        await _is_starred(db, series_id, current_user_id) if current_user_id else False
    )

    file_tree: list[dict[str, Any]] | None = None
    rows = await BlogContentRepository(db).list_paths(series_id)
    if rows:
        file_tree = _paths_to_file_tree(rows)

    return BlogSeriesDetail.model_validate(series).model_copy(
        update={"star_count": sc, "is_starred": starred, "file_tree": file_tree}
    )


async def update_series(
    db: DbSession, series_id: uuid.UUID, user_id: uuid.UUID, info: BlogSeriesUpdate
) -> BlogSeriesInfo:
    series = await _lock_series(db, series_id, user_id)

    if info.title is not None:
        series.title = info.title
    if info.description is not None:
        series.description = info.description
    if info.cover_url is not None:
        series.cover_url = info.cover_url
    if info.status is not None:
        series.status = info.status
    series.updated_at = now_iso()

    await BlogSeriesRepository(db).flush()
    return _series_to_info(series)


async def delete_series(
    db: DbSession, series_id: uuid.UUID, user_id: uuid.UUID, as_admin: bool = False
) -> uuid.UUID:
    series = await _lock_series(db, series_id, user_id, as_admin=as_admin)
    owner_id = series.owner_id
    await BlogSeriesRepository(db).delete(series)
    return owner_id


async def toggle_star(
    db: DbSession, series_id: uuid.UUID, user_id: uuid.UUID
) -> BlogStarStatus:
    await get_or_raise(
        db, BlogSeries, BlogErr.SERIES_NOT_FOUND, BlogSeries.id == series_id
    )

    repo = BlogStarRepository(db)
    existing = await repo.get_one_star(series_id=series_id, user_id=user_id)

    if existing:
        await repo.delete(existing)
        return BlogStarStatus(
            starred=False, star_count=await _star_count(db, series_id)
        )

    await repo.create(user_id=user_id, series_id=series_id)
    return BlogStarStatus(starred=True, star_count=await _star_count(db, series_id))


# ---- comments ----


async def create_comment(
    db: DbSession, series_id: uuid.UUID, user_id: uuid.UUID, info: BlogCommentCreate
) -> BlogCommentInfo:
    await get_or_raise(
        db, BlogSeries, BlogErr.SERIES_NOT_FOUND, BlogSeries.id == series_id
    )

    if info.parent_id is not None:
        parent = await get_or_raise(
            db,
            BlogComment,
            CommonErr.INVALID_INPUT,
            BlogComment.id == info.parent_id,
            BlogComment.deleted_at.is_(None),
        )
        if parent.series_id != series_id:
            raise BizError(CommonErr.INVALID_INPUT, "Parent comment not found")

    comment = BlogComment(
        user_id=user_id,
        series_id=series_id,
        content=info.content,
        parent_id=info.parent_id,
    )
    repo = BlogCommentRepository(db)
    await repo.add(comment)
    loaded_comment = await repo.get_with_replies(comment.id)
    if loaded_comment is None:
        loaded_comment = comment
    return _comment_to_info(loaded_comment, profile=await _get_profile(db, user_id))


async def list_comments(db: DbSession, series_id: uuid.UUID) -> list[BlogCommentInfo]:
    await get_or_raise(
        db, BlogSeries, BlogErr.SERIES_NOT_FOUND, BlogSeries.id == series_id
    )

    comments = await BlogCommentRepository(db).list_in_series(series_id)

    user_ids = {c.user_id for c in comments}
    profiles = await _get_profiles(db, user_ids)

    comment_map: dict[uuid.UUID, BlogCommentInfo] = {}
    roots: list[BlogCommentInfo] = []

    for c in comments:
        info = _comment_to_info(c, profile=profiles.get(c.user_id))
        comment_map[c.id] = info

    for c in comments:
        info = comment_map[c.id]
        if c.parent_id is not None and c.parent_id in comment_map:
            comment_map[c.parent_id].replies.append(info)
        else:
            roots.append(info)

    return roots


async def delete_comment(
    db: DbSession,
    series_id: uuid.UUID,
    comment_id: uuid.UUID,
    user_id: uuid.UUID,
    as_admin: bool = False,
) -> uuid.UUID:
    comment = await get_or_raise(
        db,
        BlogComment,
        BlogErr.COMMENT_NOT_FOUND,
        BlogComment.id == comment_id,
        BlogComment.series_id == series_id,
    )
    if not as_admin and comment.user_id != user_id:
        raise BizError(CommonErr.FORBIDDEN)
    author_id = comment.user_id
    await BlogCommentRepository(db).soft_delete_subtree(comment.id)
    return author_id


# ---- files ----


def _filepath(value: str) -> str:
    if (
        not value
        or len(value) > 500
        or value.startswith("/")
        or "\\" in value
        or any(ord(c) < 32 for c in value)
        or any(part in {"", ".", ".."} for part in value.split("/"))
    ):
        raise BizError(CommonErr.INVALID_INPUT, "Invalid blog file path")
    return value


async def _lock_series(
    db: DbSession,
    series_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    as_admin: bool = False,
) -> BlogSeries:
    series = await BlogSeriesRepository(db).lock(series_id)
    if series is None:
        raise BizError(BlogErr.SERIES_NOT_FOUND)
    if not as_admin and series.owner_id != user_id:
        raise BizError(CommonErr.FORBIDDEN)
    return series


def _file_info(row: BlogContent) -> BlogFileInfo:
    return BlogFileInfo(
        filepath=row.path,
        content=row.content,
        version=row.version,
        updated_at=row.updated_at,
    )


async def get_file_content(
    db: DbSession, series_id: uuid.UUID, filepath: str
) -> dict[str, Any]:
    await get_or_raise(
        db, BlogSeries, BlogErr.SERIES_NOT_FOUND, BlogSeries.id == series_id
    )
    row = await _get_content_row(db, series_id, _filepath(filepath))
    return _file_info(row).model_dump()


async def get_owned_file(
    db: DbSession, series_id: uuid.UUID, user_id: uuid.UUID, filepath: str
) -> BlogFileInfo:
    # 编辑读走主库，与保存使用同一个版本号。
    await _lock_series(db, series_id, user_id)
    return _file_info(await _get_content_row(db, series_id, _filepath(filepath)))


async def _save_content(
    db: DbSession,
    series: BlogSeries,
    user_id: uuid.UUID,
    filepath: str,
    content: str,
    message: str | None,
    base_version: int,
    *,
    force_revision: bool = False,
) -> BlogFileInfo:
    filepath = _filepath(filepath)
    if len(content.encode("utf-8")) > 2 * 1024 * 1024:
        raise BizError(CommonErr.INVALID_INPUT, "Blog file exceeds 2 MiB")
    if message is not None and len(message) > 1000:
        raise BizError(CommonErr.INVALID_INPUT)
    repo = BlogContentRepository(db)
    row = await repo.get_row(series.id, filepath)
    current = row.version if row else 0
    if base_version < 0 or base_version != current:
        raise BizError(BlogErr.VERSION_CONFLICT)
    digest = _sha3(content)
    if row is None:
        row = BlogContent(
            series_id=series.id, path=filepath, content=content, sha3=digest, version=1
        )
        db.add(row)
        await db.flush()
    else:
        # Existing PG data has only its current revision; never invent lost history.
        if await db.get(BlogContentRevision, (row.id, row.version)) is None:
            db.add(
                BlogContentRevision(
                    content_id=row.id,
                    version=row.version,
                    content=row.content,
                    sha3=row.sha3,
                    author_id=None,
                    message="PostgreSQL baseline",
                    created_at=row.updated_at,
                )
            )
            await db.flush()
        if row.content == content and not force_revision:
            return _file_info(row)
        row.content, row.sha3 = content, digest
        row.version += 1
        row.updated_at = now_iso()
    db.add(
        BlogContentRevision(
            content_id=row.id,
            version=row.version,
            content=row.content,
            sha3=row.sha3,
            author_id=user_id,
            message=message,
            created_at=row.updated_at,
        )
    )
    series.updated_at = row.updated_at
    await db.flush()
    return _file_info(row)


async def write_series_file(
    db: DbSession,
    series_id: uuid.UUID,
    user_id: uuid.UUID,
    filepath: str,
    content: str,
    message: str | None = None,
    *,
    base_version: int,
) -> BlogFileInfo:
    series = await _lock_series(db, series_id, user_id)
    return await _save_content(
        db, series, user_id, filepath, content, message, base_version
    )


async def list_file_revisions(
    db: DbSession,
    series_id: uuid.UUID,
    user_id: uuid.UUID,
    filepath: str,
    *,
    before: int | None = None,
    limit: int = 20,
) -> list[BlogRevisionInfo]:
    await _lock_series(db, series_id, user_id)
    row = await _get_content_row(db, series_id, _filepath(filepath))
    rows = await BlogRevisionRepository(db).list_page(
        row.id, before=before, limit=max(1, min(limit, 100))
    )
    return [BlogRevisionInfo.model_validate(revision) for revision in rows]


async def get_file_revision(
    db: DbSession,
    series_id: uuid.UUID,
    user_id: uuid.UUID,
    filepath: str,
    version: int,
) -> BlogRevisionDetail:
    await _lock_series(db, series_id, user_id)
    row = await _get_content_row(db, series_id, _filepath(filepath))
    revision = await db.get(BlogContentRevision, (row.id, version))
    if revision is None:
        raise BizError(BlogErr.REVISION_NOT_FOUND)
    return BlogRevisionDetail.model_validate(revision)


async def restore_file_revision(
    db: DbSession,
    series_id: uuid.UUID,
    user_id: uuid.UUID,
    filepath: str,
    version: int,
    base_version: int,
) -> BlogFileInfo:
    series = await _lock_series(db, series_id, user_id)
    revision = await get_file_revision(db, series_id, user_id, filepath, version)
    return await _save_content(
        db,
        series,
        user_id,
        filepath,
        revision.content,
        f"Restore revision {version}",
        base_version,
        force_revision=True,
    )


# ---- publish ----


async def _ensure_board(db: DbSession, slug: str) -> uuid.UUID:
    """blog 发布时按 slug 解析板块（统一分类轴）；不存在则自动建并返回 board_id。

    板块属 content 域，经端口取（同事务），博客域不再持有 Board 模型。
    """
    return await content_port.ensure_board(db, slug)


async def publish_series_file(
    db: DbSession,
    series_id: uuid.UUID,
    user_id: uuid.UUID,
    filepath: str,
    override: dict[str, Any] | None = None,
    *,
    base_version: int,
) -> uuid.UUID:
    """把 series 指定 MDX 读出来、解析 frontmatter、落库为 content_items（blog_post，幂等更新）。

    返回统一内容项 id；category 前端自由标签映射为 boards（get-or-create）。
    """
    await _lock_series(db, series_id, user_id)
    filepath = _filepath(filepath)
    row = await _get_content_row(db, series_id, filepath)
    if row.version != base_version:
        raise BizError(BlogErr.VERSION_CONFLICT)
    content = row.content
    fm = parse_frontmatter(content)
    override = override or {}

    raw_slug = override.get("slug") or fm.get("slug") or filepath.split("/")[-1]
    slug = str(raw_slug).removesuffix(".mdx").removesuffix(".md")
    first_line = content.split("\n", 1)[0].replace("# ", "").strip()
    title = str(override.get("title") or fm.get("title") or first_line or slug)
    category_slug = str(override.get("category") or fm.get("category") or "blog")
    raw_tags: Any = override.get("tags") or fm.get("tags") or []
    if isinstance(raw_tags, str):
        normalized_tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
    elif isinstance(raw_tags, (list, tuple)):
        normalized_tags = [str(t) for t in raw_tags]
    else:
        normalized_tags = []
    tags = normalized_tags
    raw_description = override.get("description") or fm.get("description")
    description = str(raw_description) if raw_description is not None else None

    board_id = await _ensure_board(db, category_slug)
    return await content_port.publish_blog_item(
        db,
        user_id,
        board_id=board_id,
        slug=slug,
        title=title,
        content=content,
        summary=description,
        cover=None,
        tags=tags,
    )
