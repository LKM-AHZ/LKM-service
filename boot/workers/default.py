"""compose worker 服务入口：跑默认队列 worker。"""

import logging

from boot.assemble import assemble
from app.worker import run_default_worker
from app.worker_runtime import run_worker

assemble()

logger = logging.getLogger("lkm.worker_default")


async def _main() -> None:
    try:
        await run_default_worker()
    except Exception:
        logger.exception("默认 worker 异常退出")
        raise


if __name__ == "__main__":
    run_worker(_main)
