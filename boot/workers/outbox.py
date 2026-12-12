"""compose worker-outbox 服务入口：跑 outbox relay 单 owner poller（M1.1）。"""

from app.worker_runtime import run_worker
from boot.assemble import assemble
from app import metrics_relay
from app.outbox_relay import run_outbox_loop
from app.tracing import setup_tracing

assemble()


async def _main() -> None:
    # relay 进程不是 ASGI app：初始化 provider，发布 span 与 inject 进消息的 trace
    # 上下文才可用（默认关时 no-op）
    setup_tracing(service_suffix="-outbox")
    metrics_relay.start_publisher()
    await run_outbox_loop()


if __name__ == "__main__":
    run_worker(_main)
