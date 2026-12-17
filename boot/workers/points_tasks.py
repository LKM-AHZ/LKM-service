"""compose worker-points-tasks 服务入口：points 每日任务推进订阅（扇出 3/3）。"""

from app.worker import run_points_tasks_worker
from app.worker_runtime import run_worker
from boot.assemble import assemble

assemble()


async def _main() -> None:
    await run_points_tasks_worker()


if __name__ == "__main__":
    run_worker(_main)
