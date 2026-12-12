"""compose worker-notification 服务入口：跑站内信生成 worker（M6.8）。"""

from app.worker_runtime import run_worker
from boot.assemble import assemble
from app.worker import run_notification_worker

assemble()


async def _main() -> None:
    await run_notification_worker()


if __name__ == "__main__":
    run_worker(_main)
