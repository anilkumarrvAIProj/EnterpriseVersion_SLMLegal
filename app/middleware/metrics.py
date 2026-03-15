"""
app/middleware/metrics.py
──────────────────────────
Prometheus metrics middleware.
Implemented as pure ASGI middleware to avoid asyncpg event loop conflicts.
"""
import time
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.requests import Request

try:
    from prometheus_client import (
        Counter, Histogram,
        generate_latest, CONTENT_TYPE_LATEST, REGISTRY,
    )
    _PROM = True
except ImportError:
    _PROM = False

from app.config import settings

if _PROM:
    REQUEST_COUNT = Counter(
        "neuraldock_http_requests_total",
        "Total HTTP requests",
        ["method", "path", "status"],
    )
    REQUEST_LATENCY = Histogram(
        "neuraldock_http_request_duration_seconds",
        "HTTP request latency",
        ["method", "path"],
        buckets=[0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0],
    )


class MetricsMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not settings.metrics_enabled or not _PROM:
            await self.app(scope, receive, send)
            return

        import re
        path = scope.get("path", "")
        path = re.sub(
            r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}',
            '{id}', path, flags=re.IGNORECASE,
        )
        method  = scope.get("method", "GET")
        start   = time.perf_counter()
        status_code = 500

        async def send_wrapper(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed = time.perf_counter() - start
            REQUEST_COUNT.labels(method=method, path=path, status=str(status_code)).inc()
            REQUEST_LATENCY.labels(method=method, path=path).observe(elapsed)


def metrics_endpoint():
    from starlette.responses import Response
    if not _PROM:
        return Response(content="# prometheus-client not installed\n", media_type="text/plain")
    return Response(content=generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)
