"""Preserve existing PG content and its exact version when retiring Git metadata."""

import importlib.util
import uuid
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text

from app.modules.blog.models import BlogContent, BlogContentRevision, BlogSeries


def _upgrade(connection):
    path = Path(__file__).resolve().parents[1] / "alembic/versions/0007_blog_postgres.py"
    spec = importlib.util.spec_from_file_location("blog_postgres_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with Operations.context(MigrationContext.configure(connection)):
        module.upgrade()


async def test_upgrade_renames_legacy_identifier_and_seeds_current_revision_once(db):
    series = BlogSeries(owner_id=uuid.uuid4(), title="Existing", slug="legacy-name")
    db.add(series)
    await db.flush()
    content = BlogContent(series_id=series.id, path="posts/a.md", content="PG truth",
                          version=7, sha3=None)
    db.add(content)
    await db.flush()
    series_id, content_id = series.id, content.id
    await db.commit()
    async with db.bind.begin() as connection:
        await connection.execute(text("ALTER TABLE blog_series RENAME COLUMN slug TO repo_name"))
        await connection.execute(text("""ALTER TABLE blog_series RENAME CONSTRAINT
            uq_blog_series_slug TO blog_series_repo_name_key"""))
        await connection.execute(text("DROP TABLE blog_content_revisions"))
        await connection.run_sync(_upgrade)
        await connection.run_sync(_upgrade)
    assert (await db.get(BlogSeries, series_id, populate_existing=True)).slug == "legacy-name"
    revisions = list((await db.scalars(select(BlogContentRevision).where(
        BlogContentRevision.content_id == content_id
    ))).all())
    assert len(revisions) == 1
    assert (revisions[0].version, revisions[0].content) == (7, "PG truth")
    assert revisions[0].author_id is None
    assert (await db.get(BlogContent, content_id)).version == 7


async def test_upgrade_accepts_fresh_current_metadata(db):
    async with db.bind.begin() as connection:
        await connection.run_sync(_upgrade)
    assert list((await db.scalars(select(BlogContentRevision))).all()) == []
