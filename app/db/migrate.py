"""独立迁移入口：Kubernetes migrate Job 调用 `python -m app.db.migrate`。

Job 环境须设置 `LKM_USE_ALEMBIC=true`，并保持 `LKM_MIGRATE_ON_START=true`
（默认值）；应用进程则设 `LKM_MIGRATE_ON_START=false`，只做版本校验。
"""

from app.config import settings
from app.db.init_db import init_db
from app.db.migration_runner import run_migration_job


def main() -> None:
    if not settings.use_alembic or not settings.migrate_on_start:
        raise RuntimeError(
            "migration entry point requires LKM_USE_ALEMBIC=true "
            "and LKM_MIGRATE_ON_START=true"
        )
    run_migration_job(init_db)


if __name__ == "__main__":
    main()
