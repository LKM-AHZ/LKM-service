"""compose worker-points-stats 服务入口：points 行为计数/成就订阅（扇出 2/3）。"""

from app.worker import run_points_stats_worker
from app.worker_runtime import run_worker
from boot.assemble import assemble

assemble()


async def _main() -> None:
    await run_points_stats_worker()


if __name__ == "__main__":
    run_worker(_main)
