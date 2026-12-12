"""compose worker-notify 服务入口：跑对象事件通知队列 worker。"""

from app.worker import run_notify_worker
from app.worker_runtime import run_worker
from boot.assemble import assemble

assemble()


async def _main() -> None:
    await run_notify_worker()


if __name__ == "__main__":
    run_worker(_main)
