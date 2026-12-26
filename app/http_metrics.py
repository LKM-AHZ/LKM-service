"""Low-cardinality HTTP rate counter and an internal-only scrape listener."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from prometheus_client import REGISTRY, start_http_server
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import settings
from app.metrics import _counter

SERVICE = "backend"
REGISTRY_FOR_EXPORT = REGISTRY
requests = _counter(
    "lkm_http_requests_total",
    "Completed non-probe HTTP requests",
    ("service",),
)
completed = requests.labels(SERVICE)
completed.inc(0)
PROBES = {
    "/liveness",
    "/readiness",
    "/health",
    "/api/v1/liveness",
    "/api/v1/readiness",
    "/api/v1/health",
}


class RequestRateMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in PROBES | {
            settings.metrics_endpoint
        }:
            await self.app(scope, receive, send)
            return
        counted = False

        async def capture(message: Message) -> None:
            nonlocal counted
            await send(message)
            if (
                message["type"] == "http.response.body"
                and not message.get("more_body", False)
                and not counted
            ):
                counted = True
                completed.inc()

        await self.app(scope, receive, capture)


def install(app: FastAPI) -> None:
    if settings.metrics_enabled and not getattr(app.state, "http_rate_metrics", False):
        app.add_middleware(RequestRateMiddleware)
        app.state.http_rate_metrics = True


@asynccontextmanager
async def exporter() -> AsyncIterator[None]:
    # A separate listener avoids the public API's TrustedHost/CORS machinery
    # rejecting Prometheus DNS discovery targets addressed by their Pod IPs.
    if not settings.metrics_enabled or not settings.metrics_port:
        yield
        return
    server, thread = start_http_server(
        settings.metrics_port,
        addr="0.0.0.0",
        registry=REGISTRY_FOR_EXPORT,
    )
    try:
        yield
    finally:

        def close() -> None:
            try:
                server.shutdown()
            finally:
                server.server_close()
                thread.join(timeout=5)

        await asyncio.to_thread(close)
