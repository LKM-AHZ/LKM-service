"""compose worker-send 服务入口：跑发送队列 worker。"""

from app.worker_runtime import run_worker
from boot.assemble import assemble
from app.worker import run_send_worker

assemble()


async def _main() -> None:
    await run_send_worker()


if __name__ == "__main__":
    run_worker(_main)
