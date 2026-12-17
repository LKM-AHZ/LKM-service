"""compose worker-dlq 服务入口：消费死信队列并落库。

消费逻辑在 ``core.worker_dlq``（core 侧），但模型注册与端口绑定需要先装配——
故入口留在 boot，core 不再提供 ``__main__``。
"""

from app.worker_runtime import run_worker
from boot.assemble import assemble

assemble()

from app.worker_dlq import consume_dlq  # noqa: E402


async def _main() -> None:
    await consume_dlq()


if __name__ == "__main__":
    run_worker(_main)
