"""独立迁移入口：Kubernetes migrate Job 调用 `python -m app.db.migrate`。

Job 环境须设置 `LKM_USE_ALEMBIC=true`，并保持 `LKM_MIGRATE_ON_START=true`
（默认值）；应用进程则设 `LKM_MIGRATE_ON_START=false`，只做版本校验。
"""

import asyncio

from app.db.init_db import init_db


def main() -> None:
    asyncio.run(init_db())


if __name__ == "__main__":
    main()
