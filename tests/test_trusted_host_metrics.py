"""Prometheus 以 Pod IP 抓 /metrics，不能因此触发 TrustedHost 400。"""

from httpx import ASGITransport, AsyncClient

from app.middleware import MetricsPathTrustedHostMiddleware


async def _ok_app(scope, receive, send):
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/plain")],
        }
    )
    await send({"type": "http.response.body", "body": b"ok"})


async def test_metrics_path_skips_trusted_host_check():
    app = MetricsPathTrustedHostMiddleware(_ok_app, allowed_hosts=["backend"])
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://10.0.0.7") as client:
        assert (await client.get("/metrics")).status_code == 200
        assert (await client.get("/other")).status_code == 400
