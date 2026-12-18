"""补齐历史成就（幂等，不重放积分奖励）：python -m scripts.backfill_contribution_achievements。"""

import asyncio

from app.db.session import new_worker_session
from app.modules.points.engine import reconcile_source_achievements
from app.ports.snapshot import list_user_snapshots
from boot.assemble import assemble


async def main() -> None:
    assemble()
    db = await new_worker_session()
    try:
        offset = 0
        while True:
            rows, total = await list_user_snapshots(db, offset=offset, limit=100)
            for row in rows:
                await reconcile_source_achievements(db, row.id)
            await db.commit()
            offset += len(rows)
            print(f"processed={offset}/{total}")
            if not rows or offset >= total:
                break
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
