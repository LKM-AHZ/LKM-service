"""Cross-connection CAS, revision recovery and atomic PostgreSQL blog writes."""

import asyncio
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.err import BizError, CommonErr
from app.modules.blog.errors import BlogErr
from app.modules.blog.frontmatter import parse_frontmatter
from app.modules.blog.models import BlogContent, BlogContentRevision, BlogSeries
from app.modules.blog.schemas import BlogSeriesCreate
from app.modules.blog.service import (
    create_series,
    delete_series,
    get_file_content,
    get_file_revision,
    list_file_revisions,
    publish_series_file,
    restore_file_revision,
    write_series_file,
)


@pytest.fixture
async def series(db):
    owner = uuid.uuid4()
    series = await create_series(db, owner, BlogSeriesCreate(title="PG blog"))
    await db.commit()
    return series.id, owner


async def test_concurrent_first_save_and_edit_require_the_exact_base(db, series):
    series_id, owner = series
    engine = create_async_engine(db.bind.url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def save(content, base):
        async with factory() as session:
            try:
                row = await write_series_file(
                    session, series_id, owner, "a.md", content, base_version=base
                )
                await session.commit()
                return row.version
            except BizError as exc:
                await session.rollback()
                return exc.errcode

    try:
        created = await asyncio.gather(save("first", 0), save("second", 0))
        assert created.count(1) == 1
        assert created.count(BlogErr.VERSION_CONFLICT) == 1
        edited = await asyncio.gather(save("edit one", 1), save("edit two", 1))
        assert edited.count(2) == 1
        assert edited.count(BlogErr.VERSION_CONFLICT) == 1
    finally:
        await engine.dispose()
    assert await db.scalar(select(func.count()).select_from(BlogContent)) == 1
    assert await db.scalar(select(func.count()).select_from(BlogContentRevision)) == 2


async def test_restore_appends_history_checks_owner_and_rejects_stale_publish(
    db, series
):
    series_id, owner = series
    await write_series_file(db, series_id, owner, "a.md", "first", base_version=0)
    await write_series_file(db, series_id, owner, "a.md", "second", base_version=1)
    with pytest.raises(BizError) as forbidden:
        await get_file_revision(db, series_id, uuid.uuid4(), "a.md", 1)
    assert forbidden.value.errcode == CommonErr.FORBIDDEN
    with pytest.raises(BizError) as conflict:
        await publish_series_file(db, series_id, owner, "a.md", base_version=1)
    assert conflict.value.errcode == BlogErr.VERSION_CONFLICT
    restored = await restore_file_revision(db, series_id, owner, "a.md", 1, 2)
    assert (restored.content, restored.version) == ("first", 3)
    assert (
        await get_file_revision(db, series_id, owner, "a.md", 2)
    ).content == "second"
    first_page = await list_file_revisions(db, series_id, owner, "a.md", limit=2)
    assert [r.version for r in first_page] == [3, 2]
    earlier = await list_file_revisions(db, series_id, owner, "a.md", before=2)
    assert [r.version for r in earlier] == [1]
    assert first_page[0].author_id == owner
    assert first_page[0].message == "Restore revision 1"


async def test_save_rollback_preserves_current_and_history_and_delete_cascades(
    db, series
):
    series_id, owner = series
    await write_series_file(db, series_id, owner, "a.md", "first", base_version=0)
    await db.commit()
    await write_series_file(db, series_id, owner, "a.md", "uncommitted", base_version=1)
    await db.rollback()
    assert (await get_file_content(db, series_id, "a.md"))["content"] == "first"
    assert await db.scalar(select(func.count()).select_from(BlogContentRevision)) == 1
    await delete_series(db, series_id, owner)
    assert await db.get(BlogSeries, series_id) is None
    assert await db.scalar(select(func.count()).select_from(BlogContentRevision)) == 0


def test_frontmatter_preserves_embedded_delimiters():
    assert parse_frontmatter('---\ntitle: "before---after"\n---\n# body') == {
        "title": "before---after"
    }
    assert parse_frontmatter("# plain text") == {}
