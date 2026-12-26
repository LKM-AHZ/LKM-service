"""为升级前文件补齐媒体元数据；按 UUID 游标分批提交，可安全重复执行。"""

import asyncio
import uuid

from sqlalchemy import or_, select

from app.db.session import new_worker_session
from app.modules.files.models import FileStatus, LibraryFile
from app.modules.files.thumbnails import generate_variants_for_library_file
from app.storage.factory import get_storage
from boot.assemble import assemble


async def main() -> None:
    assemble()
    cursor: uuid.UUID | None = None
    count = 0
    storage = get_storage()
    db = await new_worker_session()
    try:
        while True:
            query = (
                select(LibraryFile)
                .where(
                    LibraryFile.status != FileStatus.DELETED,
                    or_(
                        LibraryFile.mime_type.like("image/%"),
                        LibraryFile.mime_type.like("video/%"),
                        LibraryFile.mime_type.like("audio/%"),
                    ),
                )
                .order_by(LibraryFile.id)
                .limit(100)
            )
            if cursor:
                query = query.where(LibraryFile.id > cursor)
            rows = (await db.scalars(query)).all()
            if not rows:
                break
            for row in rows:
                await generate_variants_for_library_file(db, row.id, storage)
                count += 1
            cursor = rows[-1].id
            await db.commit()
        print(f"processed={count}")
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
