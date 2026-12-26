"""Rate counters ignore probes/WS and count streaming responses exactly once."""

from unittest.mock import Mock

import pytest
from auth import http_metrics as authentication

from app import http_metrics as business


@pytest.fixture(params=[business, authentication], ids=["backend", "auth"])
def metrics(request):
    return request.param


async def test_stream_counts_only_after_successful_final_body(metrics, monkeypatch):
    counter = Mock()
    monkeypatch.setattr(metrics, "completed", counter)
    messages = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"a", "more_body": True})
        counter.inc.assert_not_called()
        await send({"type": "http.response.body", "body": b"b", "more_body": False})

    async def send(message):
        messages.append(message)

    await metrics.RequestRateMiddleware(app)(
        {"type": "http", "path": "/messages"}, None, send
    )
    counter.inc.assert_called_once_with()
    assert len(messages) == 3


@pytest.mark.parametrize(
    "scope",
    [
        {"type": "http", "path": "/metrics"},
        {"type": "http", "path": "/api/v1/readiness"},
        {"type": "http", "path": "/liveness"},
        {"type": "websocket", "path": "/socket"},
    ],
)
async def test_probes_scrapes_and_websockets_do_not_drive_rps(
    metrics, monkeypatch, scope
):
    counter = Mock()
    monkeypatch.setattr(metrics, "completed", counter)

    async def app(_scope, _receive, _send):
        pass

    await metrics.RequestRateMiddleware(app)(scope, None, None)
    counter.inc.assert_not_called()


async def test_exporter_releases_listener_even_on_lifespan_failure(
    metrics, monkeypatch
):
    server, thread = Mock(), Mock()
    monkeypatch.setattr(metrics.settings, "metrics_enabled", True)
    monkeypatch.setattr(metrics.settings, "metrics_port", 9100)
    start = Mock(return_value=(server, thread))
    monkeypatch.setattr(metrics, "start_http_server", start)
    with pytest.raises(RuntimeError, match="shutdown"):
        async with metrics.exporter():
            raise RuntimeError("shutdown")
    server.shutdown.assert_called_once()
    server.server_close.assert_called_once()
    thread.join.assert_called_once_with(timeout=5)


def test_auth_exports_only_its_private_rate_counter():
    names = {metric.name for metric in authentication.REGISTRY_FOR_EXPORT.collect()}
    assert names == {"lkm_http_requests"}
